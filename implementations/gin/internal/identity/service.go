// Package identity manages password work and opaque PostgreSQL-backed sessions.
package identity

import (
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"errors"
	"strings"
	"time"

	"github.com/TLB-Labs/web-benchmark/implementations/gin/internal/store/db"
	"github.com/jackc/pgx/v5"
	"golang.org/x/crypto/bcrypt"
)

var ErrCredentials = errors.New("invalid credentials")
var ErrSession = errors.New("invalid session")

const bcryptCost = 12

type Service struct {
	queries     *db.Queries
	bcryptSlots chan struct{}
	dummyHash   string
}

type Principal struct {
	UserID int64
	digest string
}

type Session struct {
	Token     string
	ExpiresAt time.Time
}

func New(queries *db.Queries, concurrency int) (*Service, error) {
	if concurrency < 1 {
		return nil, errors.New("bcrypt concurrency must be positive")
	}
	service := &Service{queries: queries, bcryptSlots: make(chan struct{}, concurrency)}
	var err error
	service.dummyHash, err = service.HashPassword(context.Background(), "dummy password for unknown users")
	return service, err
}

func (s *Service) acquire(ctx context.Context) error {
	select {
	case s.bcryptSlots <- struct{}{}:
		if err := ctx.Err(); err != nil {
			<-s.bcryptSlots
			return err
		}
		return nil
	case <-ctx.Done():
		return ctx.Err()
	}
}

func (s *Service) HashPassword(ctx context.Context, password string) (string, error) {
	if err := s.acquire(ctx); err != nil {
		return "", err
	}
	defer func() { <-s.bcryptSlots }()
	hash, err := bcrypt.GenerateFromPassword([]byte(password), bcryptCost)
	if err != nil {
		return "", err
	}
	// x/crypto computes corrected bcrypt but labels its output 2a.
	// Adopt the portable 2b label for the validated UTF-8 password.
	hash[2] = 'b'
	return string(hash), nil
}

func (s *Service) verify(ctx context.Context, hash, password string) error {
	if err := s.acquire(ctx); err != nil {
		return err
	}
	defer func() { <-s.bcryptSlots }()
	return bcrypt.CompareHashAndPassword([]byte(hash), []byte(password))
}

func (s *Service) SignIn(ctx context.Context, email, password string) (Session, error) {
	user, err := s.queries.CredentialsByEmail(ctx, email)
	missing := errors.Is(err, pgx.ErrNoRows)
	if err != nil && !missing {
		return Session{}, err
	}
	hash := user.PasswordHash
	if missing {
		hash = s.dummyHash
	}
	err = s.verify(ctx, hash, password)
	if err != nil && !errors.Is(err, bcrypt.ErrMismatchedHashAndPassword) {
		return Session{}, err
	}
	if missing || err != nil {
		return Session{}, ErrCredentials
	}

	var raw [32]byte
	if _, err := rand.Read(raw[:]); err != nil {
		return Session{}, err
	}
	token := base64.RawURLEncoding.EncodeToString(raw[:])
	now := time.Now().UTC().Truncate(time.Microsecond)
	expires := now.Add(24 * time.Hour)
	err = s.queries.StoreToken(ctx, db.StoreTokenParams{
		UserID: user.ID, Digest: digest(token), IssuedAt: now, ExpiresAt: expires,
	})
	return Session{Token: token, ExpiresAt: expires}, err
}

func (s *Service) Authenticate(ctx context.Context, authorization []string) (Principal, error) {
	if len(authorization) != 1 {
		return Principal{}, ErrSession
	}
	scheme, token, _ := strings.Cut(authorization[0], " ")
	if !strings.EqualFold(scheme, "Bearer") || len(token) != 43 {
		return Principal{}, ErrSession
	}
	raw, err := base64.RawURLEncoding.Strict().DecodeString(token)
	if err != nil || len(raw) != 32 || base64.RawURLEncoding.EncodeToString(raw) != token {
		return Principal{}, ErrSession
	}
	key := digest(token)
	id, err := s.queries.TokenUser(ctx, key)
	if errors.Is(err, pgx.ErrNoRows) {
		return Principal{}, ErrSession
	}
	return Principal{UserID: id, digest: key}, err
}

func (s *Service) SignOut(ctx context.Context, principal Principal) error {
	return s.queries.RevokeToken(ctx, db.RevokeTokenParams{UserID: principal.UserID, Digest: principal.digest})
}

func digest(token string) string {
	hash := sha256.Sum256([]byte(token))
	return hex.EncodeToString(hash[:])
}
