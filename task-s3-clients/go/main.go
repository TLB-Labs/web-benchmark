package main

import (
	"context"
	"crypto/sha256"
	"errors"
	"fmt"
	"io"
	"net/url"
	"os"
	"strings"
	"time"

	"github.com/aws/aws-sdk-go-v2/aws"
	"github.com/aws/aws-sdk-go-v2/config"
	"github.com/aws/aws-sdk-go-v2/service/s3"
	"github.com/aws/aws-sdk-go-v2/service/s3/types"
	"github.com/minio/minio-go/v7"
	"github.com/minio/minio-go/v7/pkg/credentials"
)

const fixtureSize = 10_000_000

var (
	endpoint = os.Getenv("S3_ENDPOINT")
	bucket   = os.Getenv("S3_BUCKET")
	region   = os.Getenv("AWS_REGION")
	access   = os.Getenv("AWS_ACCESS_KEY_ID")
	secret   = os.Getenv("AWS_SECRET_ACCESS_KEY")
)

type staticCredentials struct{}

func (staticCredentials) Retrieve(context.Context) (aws.Credentials, error) {
	return aws.Credentials{AccessKeyID: access, SecretAccessKey: secret, Source: "fixture"}, nil
}

func verify(reader io.Reader) error {
	digest := sha256.New()
	bytes, err := io.CopyBuffer(digest, reader, make([]byte, 128*1024))
	if err != nil {
		return err
	}
	expected, err := os.ReadFile("/fixture/sha256")
	if err != nil {
		return err
	}
	actual := fmt.Sprintf("%x", digest.Sum(nil))
	if bytes != fixtureSize || actual != strings.TrimSpace(string(expected)) {
		return fmt.Errorf("download mismatch: bytes=%d sha256=%s", bytes, actual)
	}
	fmt.Printf("PASS download bytes=%d sha256=%s\n", bytes, actual)
	return nil
}

func awsCheck(ctx context.Context, mode, key string) error {
	cfg, err := config.LoadDefaultConfig(ctx,
		config.WithRegion(region), config.WithCredentialsProvider(staticCredentials{}),
		config.WithRetryMaxAttempts(1),
	)
	if err != nil {
		return err
	}
	client := s3.NewFromConfig(cfg, func(options *s3.Options) {
		options.BaseEndpoint = aws.String(endpoint)
		options.UsePathStyle = true
		switch mode {
		case "when_supported":
			options.RequestChecksumCalculation = aws.RequestChecksumCalculationWhenSupported
			options.ResponseChecksumValidation = aws.ResponseChecksumValidationWhenSupported
		case "when_required":
			options.RequestChecksumCalculation = aws.RequestChecksumCalculationWhenRequired
			options.ResponseChecksumValidation = aws.ResponseChecksumValidationWhenRequired
		}
	})
	file, err := os.Open(os.Getenv("S3_FILE"))
	if err != nil {
		return err
	}
	defer file.Close()
	input := &s3.PutObjectInput{
		Bucket: &bucket, Key: &key, Body: file, ContentLength: aws.Int64(fixtureSize),
	}
	if mode == "crc64" {
		input.ChecksumAlgorithm = types.ChecksumAlgorithmCrc64nvme
	}
	_, uploadErr := client.PutObject(ctx, input)
	var downloadErr error
	if uploadErr == nil {
		fmt.Println("PASS upload file-backed PutObject")
		get := &s3.GetObjectInput{Bucket: &bucket, Key: &key}
		if mode == "crc64" {
			get.ChecksumMode = types.ChecksumModeEnabled
		}
		var result *s3.GetObjectOutput
		result, downloadErr = client.GetObject(ctx, get)
		if downloadErr == nil {
			downloadErr = verify(result.Body)
			result.Body.Close()
		}
	} else {
		fmt.Println("SKIP download after upload failure")
	}

	_, deleteErr := client.DeleteObject(ctx, &s3.DeleteObjectInput{Bucket: &bucket, Key: &key})
	if deleteErr == nil {
		_, headErr := client.HeadObject(ctx, &s3.HeadObjectInput{Bucket: &bucket, Key: &key})
		var missing *types.NotFound
		if errors.As(headErr, &missing) {
			fmt.Println("PASS delete and HEAD 404 (absent after delete)")
		} else {
			deleteErr = fmt.Errorf("HEAD after delete: %v", headErr)
		}
	}
	_, missingErr := client.DeleteObject(ctx, &s3.DeleteObjectInput{
		Bucket: &bucket, Key: aws.String(key + "-never-created"),
	})
	if missingErr == nil {
		fmt.Println("PASS delete missing key")
	}
	return errors.Join(uploadErr, downloadErr, deleteErr, missingErr)
}

func minioCheck(ctx context.Context, mode, key string) error {
	address, err := url.Parse(endpoint)
	if err != nil {
		return err
	}
	client, err := minio.New(address.Host, &minio.Options{
		Creds: credentials.NewStaticV4(access, secret, ""), Secure: address.Scheme == "https",
		Region: region, BucketLookup: minio.BucketLookupPath, TrailingHeaders: mode == "crc64",
	})
	if err != nil {
		return err
	}
	file, err := os.Open(os.Getenv("S3_FILE"))
	if err != nil {
		return err
	}
	defer file.Close()
	options := minio.PutObjectOptions{}
	if mode == "crc64" || mode == "crc64-no-trailers" {
		options.Checksum = minio.ChecksumCRC64NVME
	}
	if mode == "single" {
		options.DisableMultipart = true
	}
	_, uploadErr := client.PutObject(ctx, bucket, key, file, fixtureSize, options)
	var downloadErr error
	if uploadErr == nil {
		fmt.Println("PASS upload from file reader (buffering assessed separately)")
		var object *minio.Object
		object, downloadErr = client.GetObject(ctx, bucket, key, minio.GetObjectOptions{Checksum: mode == "crc64"})
		if downloadErr == nil {
			downloadErr = verify(object)
			object.Close()
		}
	} else {
		fmt.Println("SKIP download after upload failure")
	}

	deleteErr := client.RemoveObject(ctx, bucket, key, minio.RemoveObjectOptions{})
	if deleteErr == nil {
		_, headErr := client.StatObject(ctx, bucket, key, minio.StatObjectOptions{})
		if minio.ToErrorResponse(headErr).StatusCode == 404 {
			fmt.Println("PASS delete and HEAD 404 (absent after delete)")
		} else {
			deleteErr = fmt.Errorf("HEAD after delete: %v", headErr)
		}
	}
	missingErr := client.RemoveObject(ctx, bucket, key+"-never-created", minio.RemoveObjectOptions{})
	if missingErr == nil {
		fmt.Println("PASS delete missing key")
	}
	return errors.Join(uploadErr, downloadErr, deleteErr, missingErr)
}

func main() {
	failed := false
	for _, client := range []struct {
		name  string
		modes []string
		check func(context.Context, string, string) error
	}{
		{"go-aws", []string{"default", "when_supported", "when_required", "crc64"}, awsCheck},
		{"minio-go", []string{"default", "single", "crc64-no-trailers", "crc64"}, minioCheck},
	} {
		for _, mode := range client.modes {
			key := fmt.Sprintf("%s/%s/%s/attachment.bin", os.Getenv("S3_RUN"), client.name, mode)
			fmt.Printf("\n=== %s mode=%s key=%s ===\n", client.name, mode, key)
			ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
			if err := client.check(ctx, mode, key); err != nil {
				fmt.Printf("FAIL %v\n", err)
				failed = true
			}
			cancel()
		}
	}
	if failed {
		os.Exit(1)
	}
}
