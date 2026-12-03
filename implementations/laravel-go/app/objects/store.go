// Package objects stores attachment and report objects in the configured bucket.
package objects

import (
	"context"
	"errors"
	"io"
	"os"
	"strconv"

	awsconfig "github.com/aws/aws-sdk-go-v2/config"
	"github.com/aws/aws-sdk-go-v2/credentials"
	"github.com/aws/aws-sdk-go-v2/service/s3"
)

type Store struct {
	client *s3.Client
	bucket string
}

func Open(ctx context.Context) (*Store, error) {
	endpoint, region, bucket := os.Getenv("WB_S3_ENDPOINT"), os.Getenv("WB_S3_REGION"), os.Getenv("WB_S3_BUCKET")
	key, secret := os.Getenv("WB_S3_ACCESS_KEY_ID"), os.Getenv("WB_S3_SECRET_ACCESS_KEY")
	pathStyle, err := strconv.ParseBool(os.Getenv("WB_S3_FORCE_PATH_STYLE"))
	if endpoint == "" || region == "" || bucket == "" || key == "" || secret == "" || err != nil {
		return nil, errors.New("object storage bindings are required")
	}
	cfg, err := awsconfig.LoadDefaultConfig(ctx, awsconfig.WithRegion(region),
		awsconfig.WithCredentialsProvider(credentials.NewStaticCredentialsProvider(key, secret, "")))
	if err != nil {
		return nil, err
	}
	client := s3.NewFromConfig(cfg, func(o *s3.Options) {
		o.BaseEndpoint = &endpoint
		o.UsePathStyle = pathStyle
	})
	return &Store{client: client, bucket: bucket}, nil
}

func (s *Store) Put(ctx context.Context, key, media string, size int64, body io.ReadSeeker) error {
	_, err := s.client.PutObject(ctx, &s3.PutObjectInput{
		Bucket: &s.bucket, Key: &key, Body: body, ContentLength: &size, ContentType: &media,
	})
	return err
}

func (s *Store) Get(ctx context.Context, key string) (io.ReadCloser, error) {
	result, err := s.client.GetObject(ctx, &s3.GetObjectInput{Bucket: &s.bucket, Key: &key})
	if err != nil {
		return nil, err
	}
	return result.Body, nil
}

func (s *Store) Delete(ctx context.Context, key string) error {
	_, err := s.client.DeleteObject(ctx, &s3.DeleteObjectInput{Bucket: &s.bucket, Key: &key})
	return err
}

type storeKey struct{}

func WithStore(ctx context.Context, store *Store) context.Context {
	return context.WithValue(ctx, storeKey{}, store)
}

func From(ctx context.Context) *Store { return ctx.Value(storeKey{}).(*Store) }
