// Package clock supplies the business observation time independently of auth
// and mutation timestamps.
package clock

import "time"

type Clock struct {
	observation time.Time
}

func New(setting string) (Clock, error) {
	if setting == "" {
		return Clock{}, nil
	}
	at, err := time.Parse(time.RFC3339Nano, setting)
	return Clock{observation: at}, err
}

func (c Clock) Observe() time.Time {
	if !c.observation.IsZero() {
		return c.observation
	}
	return time.Now().UTC()
}
