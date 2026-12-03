package api

import (
	"errors"
	"net/http/httptest"
	"strings"
	"testing"
)

func TestEmailNormalisesOnlyASCII(t *testing.T) {
	if value, code := email("  USER@Example.Test "); value != "user@example.test" || code != "" {
		t.Fatal("ASCII email did not normalise")
	}
	// Unicode lowercasing alone would turn the Kelvin sign into an ASCII k.
	for _, address := range []string{"K@example.test", strings.Repeat("é", 130) + "@example.test"} {
		if _, code := email(address); code != "invalid_format" {
			t.Fatalf("non-ASCII email returned field code %q", code)
		}
	}
}

func TestJSONMediaTypeRejectsUnicodeCaseFold(t *testing.T) {
	req := httptest.NewRequest("POST", "/register", strings.NewReader("{}"))
	req.Header.Set("Content-Type", "application/jſon")
	err := (contractJSON{}).Bind(req, bindFields(func(*object) {}))
	var problem *problem
	if !errors.As(err, &problem) || problem.Status != 415 {
		t.Fatalf("wanted unsupported media type, got %v", err)
	}
}
