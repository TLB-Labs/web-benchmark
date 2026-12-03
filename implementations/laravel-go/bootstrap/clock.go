package bootstrap

import "time"

// BusinessClock is the observation clock for overdue work and the dashboard.
// Authentication and command timestamps use the system clock.
type BusinessClock struct{ observed time.Time }

func ParseBusinessClock(raw string) (BusinessClock, error) {
	if raw == "" {
		return BusinessClock{}, nil
	}
	value, err := time.Parse(time.RFC3339Nano, raw)
	return BusinessClock{observed: value}, err
}

func (c BusinessClock) Now() time.Time {
	if !c.observed.IsZero() {
		return c.observed.UTC()
	}
	return time.Now().UTC()
}
