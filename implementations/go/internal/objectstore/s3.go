package objectstore

import (
	"context"
	"errors"
	"io"
	"net/url"
	"os"

	"github.com/aws/aws-sdk-go-v2/aws"
	"github.com/aws/aws-sdk-go-v2/credentials"
	"github.com/aws/aws-sdk-go-v2/service/s3"
)

type Store struct {
	client *s3.Client
	bucket string
}

func FromEnvironment() (*Store, error) {
	endpoint := os.Getenv("WB_S3_ENDPOINT")
	region := os.Getenv("WB_S3_REGION")
	bucket := os.Getenv("WB_S3_BUCKET")
	access := os.Getenv("WB_S3_ACCESS_KEY_ID")
	secret := os.Getenv("WB_S3_SECRET_ACCESS_KEY")
	address, err := url.Parse(endpoint)
	if err != nil || address.Host == "" || (address.Scheme != "http" && address.Scheme != "https") ||
		region == "" || bucket == "" || access == "" || secret == "" {
		return nil, errors.New("invalid object storage configuration")
	}
	client := s3.New(s3.Options{
		BaseEndpoint: aws.String(endpoint),
		Region:       region,
		UsePathStyle: true,
		Credentials:  aws.NewCredentialsCache(credentials.NewStaticCredentialsProvider(access, secret, "")),
	})
	return &Store{client: client, bucket: bucket}, nil
}

func (s *Store) Put(ctx context.Context, key, mediaType string, content io.ReadSeeker, size int64) error {
	_, err := s.client.PutObject(ctx, &s3.PutObjectInput{
		Bucket: &s.bucket, Key: &key, ContentType: &mediaType, ContentLength: &size, Body: content,
	})
	return err
}

func (s *Store) Open(ctx context.Context, key string) (io.ReadCloser, int64, error) {
	result, err := s.client.GetObject(ctx, &s3.GetObjectInput{Bucket: &s.bucket, Key: &key})
	if err != nil {
		return nil, 0, err
	}
	if result.ContentLength == nil || *result.ContentLength < 0 {
		result.Body.Close()
		return nil, 0, errors.New("invalid object length")
	}
	return result.Body, *result.ContentLength, nil
}

func (s *Store) Delete(ctx context.Context, key string) error {
	_, err := s.client.DeleteObject(ctx, &s3.DeleteObjectInput{Bucket: &s.bucket, Key: &key})
	return err
}
