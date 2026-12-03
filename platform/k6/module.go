// Package wb exposes the executor-assigned slot to the replay script.
package wb

import (
	"strconv"

	"go.k6.io/k6/v2/js/modules"
	"go.k6.io/k6/v2/lib/wbtrace"
)

type module struct{}
type instance struct{ vu modules.VU }

func New() modules.Module { return module{} }

func (module) NewModuleInstance(vu modules.VU) modules.Instance { return instance{vu} }

func (i instance) Exports() modules.Exports {
	current := func() *wbtrace.Slot {
		slot := wbtrace.CurrentSlot(i.vu.Context())
		if slot == nil {
			panic(i.vu.Runtime().NewGoError(errNoSlot{}))
		}
		return slot
	}
	return modules.Exports{Named: map[string]any{
		"ordinal": func() int { return current().Ordinal() },
		"send":    func() { current().Send() },
		"receive": func() { current().Receive() },
		"observe": func(status, code, problem, flags, sent, received int, idText string, version int64) error {
			id, err := strconv.ParseInt(idText, 10, 64)
			if err != nil {
				return err
			}
			return current().Observe(status, code, problem, flags, sent, received, id, version)
		},
	}}
}

type errNoSlot struct{}

func (errNoSlot) Error() string {
	return "workload script requires an instrumented constant-arrival executor"
}
