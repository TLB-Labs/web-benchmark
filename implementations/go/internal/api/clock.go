package api

import "time"

// Clock keeps the business observation instant separate from command time.
type Clock struct {
	businessNow time.Time
}

func NewClock(observation string) (Clock, error) {
	if observation == "" {
		return Clock{}, nil
	}
	instant, err := time.Parse(time.RFC3339Nano, observation)
	return Clock{businessNow: instant}, err
}

func (c Clock) BusinessNow() time.Time {
	if c.businessNow.IsZero() {
		return c.now()
	}
	return c.businessNow
}

func (Clock) now() time.Time { return time.Now().UTC().Truncate(time.Microsecond) }
