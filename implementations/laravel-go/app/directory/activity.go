package directory

import (
	"context"
	"encoding/json"
	"reflect"
	"strconv"
	"time"

	"go.laravel.com/db"
)

type values map[string]any

func recordActivity(ctx context.Context, actorID, organisationID int64, now time.Time, recordType, action string, recordID int64, before, after values) error {
	if before != nil && after != nil {
		for key, old := range before {
			if reflect.DeepEqual(old, after[key]) {
				delete(before, key)
				delete(after, key)
			}
		}
	}
	oldJSON, err := activityValues(before)
	if err != nil {
		return err
	}
	newJSON, err := activityValues(after)
	if err != nil {
		return err
	}
	return db.Table("activity_records").Insert(ctx, db.Values{
		"organisation_id": organisationID, "actor_membership_id": actorID,
		"record_type": recordType, "record_id": recordID, "action": action,
		"before_values": oldJSON, "after_values": newJSON,
		"occurred_at": now, "created_at": now, "updated_at": now,
	})
}

func activityValues(v values) (*string, error) {
	if v == nil {
		return nil, nil
	}
	data, err := json.Marshal(v)
	text := string(data)
	return &text, err
}

func idString(id int64) string { return strconv.FormatInt(id, 10) }
