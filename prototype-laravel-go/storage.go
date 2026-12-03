package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"net/http/httputil"
	"net/url"
	"os"
	"strings"
	"sync"
	"time"

	"github.com/aws/aws-sdk-go-v2/aws"
	awsconfig "github.com/aws/aws-sdk-go-v2/config"
	"github.com/aws/aws-sdk-go-v2/credentials"
	"github.com/aws/aws-sdk-go-v2/service/s3"
	"go.laravel.com/config"
	"go.laravel.com/storage"
)

const bucket = "prototype-files"

func s3Endpoint() string { return os.Getenv("S3_ENDPOINT") }

func nativeDisk(endpoint string) (*storage.Disk, error) {
	return storage.New(config.Filesystems{Default: "s3", Disks: map[string]config.Disk{
		"s3": config.S3Disk{
			Bucket: bucket, Region: "us-east-1", Endpoint: endpoint, PathStyle: true,
			Credentials: config.AWSCredentials{AccessKeyID: "prototype", SecretAccessKey: "prototype-secret"},
		},
	}}, ".", nil)
}

func sdkClient(ctx context.Context, endpoint string) (*s3.Client, error) {
	cfg, err := awsconfig.LoadDefaultConfig(ctx, awsconfig.WithRegion("us-east-1"),
		awsconfig.WithCredentialsProvider(credentials.NewStaticCredentialsProvider("prototype", "prototype-secret", "")))
	if err != nil {
		return nil, err
	}
	return s3.NewFromConfig(cfg, func(options *s3.Options) {
		options.BaseEndpoint = aws.String(endpoint)
		options.UsePathStyle = true
	}), nil
}

func deleteObject(ctx context.Context, key string) error {
	client, err := sdkClient(ctx, s3Endpoint())
	if err != nil {
		return err
	}
	_, err = client.DeleteObject(ctx, &s3.DeleteObjectInput{Bucket: aws.String(bucket), Key: &key})
	return err
}

func storageProbe(ctx context.Context, mode string) error {
	client, err := sdkClient(ctx, s3Endpoint())
	if err != nil {
		return err
	}
	if mode == "init" {
		_, err := client.CreateBucket(ctx, &s3.CreateBucketInput{Bucket: aws.String(bucket)})
		return err
	}
	if mode == "seed" {
		disk, err := nativeDisk(s3Endpoint())
		if err != nil {
			return err
		}
		return disk.Put(ctx, "delete-object", []byte("fixture"))
	}
	if mode == "missing" || mode == "present" {
		disk, err := nativeDisk(s3Endpoint())
		if err != nil {
			return err
		}
		missing, err := disk.Missing(ctx, "delete-object")
		if err == nil && missing != (mode == "missing") {
			return fmt.Errorf("unexpected object presence: missing=%t", missing)
		}
		return err
	}
	upstream, err := url.Parse(s3Endpoint())
	if err != nil {
		return err
	}
	proxy := httputil.NewSingleHostReverseProxy(upstream)
	// Keep the client's original HTTP Host so the SigV4 signature is valid.
	proxy.FlushInterval = -1
	diskEndpoint := httptest.NewServer(proxy)
	defer diskEndpoint.Close()
	disk, err := nativeDisk(diskEndpoint.URL)
	if err != nil {
		return err
	}
	sdk, err := sdkClient(ctx, diskEndpoint.URL)
	if err != nil {
		return err
	}
	var wire []wireRequest
	var gateMu sync.Mutex
	var unblock chan struct{}
	proxy.ModifyResponse = func(res *http.Response) error {
		req := res.Request
		row := wireRequest{req.Method, req.URL.EscapedPath(), req.URL.Query().Has("partNumber"),
			req.ContentLength, req.Header.Get("X-Amz-Content-Sha256"), req.Header.Get("X-Amz-Checksum-Crc32"),
			req.Header.Get("X-Amz-Sdk-Checksum-Algorithm"), req.Header.Get("X-Amz-Checksum-Mode"),
			res.Header.Get("X-Amz-Checksum-Crc32"), res.StatusCode}
		gateMu.Lock()
		defer gateMu.Unlock()
		wire = append(wire, row)
		trace("s3_wire", mode, map[string]any{"request": row})
		if req.Method == "GET" && res.StatusCode == 200 {
			if req.URL.Query().Has("response-cache-control") {
				res.Body = &damagedBody{ReadCloser: res.Body}
			} else if unblock != nil {
				res.Body = &gatedBody{ReadCloser: res.Body, remaining: 65536, unblock: unblock}
			}
		}
		return nil
	}
	for _, size := range []int64{17, 1_048_577, 10_000_000} {
		file, hash, err := fixture(size)
		if err != nil {
			return err
		}
		defer os.Remove(file.Name())
		defer file.Close()
		key := fmt.Sprintf("%s/%d.bin", mode, size)
		if mode == "native" {
			err = disk.WriteStream(ctx, key, file)
		} else {
			_, err = sdk.PutObject(ctx, &s3.PutObjectInput{Bucket: aws.String(bucket), Key: &key, ContentLength: &size, Body: file})
		}
		if err != nil {
			return err
		}

		// The upstream stops after 64 KiB until the caller reads the first bytes.
		// The assertion applies to downloads larger than the gate.
		var readCtx = ctx
		cancel := func() {}
		var gate chan struct{}
		if size > 65536 {
			gate = make(chan struct{})
			gateMu.Lock()
			unblock = gate
			gateMu.Unlock()
			readCtx, cancel = context.WithTimeout(ctx, 8*time.Second)
		}
		err = readAndVerify(readCtx, mode, disk, sdk, key, size, hash, gate)
		cancel()
		gateMu.Lock()
		unblock = nil
		gateMu.Unlock()
		if err != nil {
			return err
		}
		if mode == "sdk" && size == 17 {
			damaged, err := sdk.GetObject(ctx, &s3.GetObjectInput{Bucket: aws.String(bucket), Key: &key, ResponseCacheControl: aws.String("no-store")})
			if err != nil {
				return err
			}
			_, err = io.Copy(io.Discard, damaged.Body)
			damaged.Body.Close()
			if err == nil || !strings.Contains(strings.ToLower(err.Error()), "checksum") {
				return fmt.Errorf("SDK should reject the test proxy's corrupted GET: %v", err)
			}
			trace("checksum_rejected_corruption", mode, map[string]any{"error": err.Error()})
		}
		for _, target := range []string{key, key + ".never-created"} {
			if mode == "native" {
				err = disk.Delete(ctx, target)
			} else {
				_, err = sdk.DeleteObject(ctx, &s3.DeleteObjectInput{Bucket: aws.String(bucket), Key: &target})
			}
			if err != nil {
				return err
			}
		}
		missing, err := disk.Missing(ctx, key)
		if err != nil || !missing {
			return fmt.Errorf("object should be absent after deletion: %v", err)
		}
	}
	gateMu.Lock()
	defer gateMu.Unlock()
	return verifyWire(mode, wire)
}

type wireRequest struct {
	Method        string
	Path          string
	MultipartPart bool
	Length        int64
	PayloadHash   string
	RequestCRC32  string
	SDKAlgorithm  string
	ChecksumMode  string
	ResponseCRC32 string
	Status        int
}

func verifyWire(mode string, wire []wireRequest) error {
	var largeParts, singlePuts []int64
	var checksummedWrites, validatedReads int
	for _, row := range wire {
		if row.Method == "PUT" {
			if row.MultipartPart {
				largeParts = append(largeParts, row.Length)
			} else {
				singlePuts = append(singlePuts, row.Length)
			}
			if mode == "native" && (row.PayloadHash != "UNSIGNED-PAYLOAD" || row.RequestCRC32 != "") {
				return fmt.Errorf("unexpected native PUT signatures or checksums")
			}
			if row.RequestCRC32 != "" && row.RequestCRC32 == row.ResponseCRC32 && row.Status == 200 {
				checksummedWrites++
			}
		}
		if row.Method == "GET" && row.ChecksumMode == "ENABLED" && row.ResponseCRC32 != "" && row.Status == 200 {
			validatedReads++
		}
	}
	if mode == "native" && (fmt.Sprint(largeParts) != "[8388608 1611392]" || checksummedWrites != 0 || validatedReads != 0) {
		return fmt.Errorf("unexpected native multipart or checksum behavior")
	}
	if mode == "sdk" && (len(largeParts) != 0 || fmt.Sprint(singlePuts) != "[17 1048577 10000000]" || checksummedWrites != 3 || validatedReads != 4) {
		return fmt.Errorf("unexpected SDK checksum behavior: uploads=%d downloads=%d", checksummedWrites, validatedReads)
	}
	trace("checksum_summary", mode, map[string]any{"multipart_part_lengths": largeParts, "crc32_uploads": checksummedWrites, "crc32_get_responses": validatedReads})
	return nil
}

func fixture(size int64) (*os.File, [32]byte, error) {
	file, err := os.CreateTemp("", "wb87-object-")
	if err != nil {
		return nil, [32]byte{}, err
	}
	block := make([]byte, 65536)
	for i := range block {
		block[i] = byte((i*43 + (i>>8)*17) % 251)
	}
	h := sha256.New()
	for left := size; left > 0; left -= int64(len(block)) {
		if _, err := io.MultiWriter(file, h).Write(block[:min(int64(len(block)), left)]); err != nil {
			file.Close()
			os.Remove(file.Name())
			return nil, [32]byte{}, err
		}
	}
	_, err = file.Seek(0, io.SeekStart)
	return file, [32]byte(h.Sum(nil)), err
}

func readAndVerify(ctx context.Context, mode string, disk *storage.Disk, sdk *s3.Client, key string, size int64, hash [32]byte, gate chan struct{}) error {
	var body io.ReadCloser
	var err error
	if mode == "native" {
		body, err = disk.ReadStream(ctx, key)
	} else {
		var out *s3.GetObjectOutput
		out, err = sdk.GetObject(ctx, &s3.GetObjectInput{Bucket: aws.String(bucket), Key: &key})
		if err == nil {
			body = out.Body
		}
	}
	if err != nil {
		return err
	}
	defer body.Close()
	h := sha256.New()
	var first int
	if gate != nil {
		buf := make([]byte, 4096)
		first, err = io.ReadFull(body, buf)
		close(gate)
		if err != nil {
			return err
		}
		h.Write(buf)
		trace("first_bytes_before_upstream_released", mode, map[string]any{"key": key, "bytes": first})
	}
	n, err := io.CopyBuffer(h, body, make([]byte, 65536))
	if err != nil {
		return err
	}
	if n+int64(first) != size || !bytes.Equal(h.Sum(nil), hash[:]) {
		return errors.New("download bytes differ")
	}
	trace("round_trip", mode, map[string]any{"size": size, "sha256": fmt.Sprintf("%x", hash)})
	return nil
}

type gatedBody struct {
	io.ReadCloser
	remaining int
	unblock   <-chan struct{}
}

func (b *gatedBody) Read(p []byte) (int, error) {
	if b.remaining == 0 {
		select {
		case <-b.unblock:
		case <-time.After(9 * time.Second):
			return 0, errors.New("client buffered the stream")
		}
		return b.ReadCloser.Read(p)
	}
	n, err := b.ReadCloser.Read(p[:min(len(p), b.remaining)])
	b.remaining -= n
	return n, err
}

type damagedBody struct {
	io.ReadCloser
	flipped bool
}

func (b *damagedBody) Read(p []byte) (int, error) {
	n, err := b.ReadCloser.Read(p)
	if n > 0 && !b.flipped {
		p[0] ^= 1
		b.flipped = true
	}
	return n, err
}
