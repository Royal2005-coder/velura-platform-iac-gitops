package render

import (
	"reflect"
	"testing"

	"ctx/internal/model"
)

func shown(sha string) model.Record {
	return model.Record{Decision: model.Decision{SHA: sha, Stated: true, Decision: "d " + sha}}
}

func TestScopePath(t *testing.T) {
	for scope, want := range map[string]string{
		"a.tf": "a.tf", "a.tf:3-4": "a.tf", "a.tf:12": "a.tf", "dir/x:y.tf": "dir/x:y.tf", "a:": "a:", "": "",
	} {
		if got := ScopePath(scope); got != want {
			t.Errorf("ScopePath(%q) = %q, want %q", scope, got, want)
		}
	}
}

func TestUnion_KeepsWhatWasShownForOtherLines(t *testing.T) {
	baseline := model.Report{Scope: "a.tf:1-2", Active: []model.Record{shown("a"), shown("b")},
		OpenIncidents: []model.OpenIncident{{SHA: "a", Summary: "broke"}}}
	current := model.Report{Scope: "a.tf:3-4", Active: []model.Record{shown("b"), shown("c")}}

	u := Union(current, baseline)
	var shas []string
	for _, r := range u.Active {
		shas = append(shas, r.SHA)
	}
	if u.Scope != "a.tf" || !reflect.DeepEqual(shas, []string{"b", "c", "a"}) || len(u.OpenIncidents) != 0 {
		t.Fatalf("union = %+v", u)
	}
	// An incident is state: the baseline's is dropped, so it fires again if it is still open.
	// The next edit of lines 1-2 shows nothing new; one reaching a decision never shown does.
	if d := DeltaOf(model.Report{Scope: "a.tf:1-2", Active: []model.Record{shown("a"), shown("b")}}, u); !d.Empty() {
		t.Errorf("delta = %+v, want nothing new", d)
	}
	if d := DeltaOf(model.Report{Scope: "a.tf:5-6", Active: []model.Record{shown("e")}}, u); len(d.Active) != 1 {
		t.Errorf("delta = %+v, want the decision not shown before", d)
	}
}

func TestUnion_ACommitIsJudgedByTheCurrentReportAlone(t *testing.T) {
	baseline := model.Report{Scope: "a.tf", Active: []model.Record{shown("a")}}
	orphaned := Union(model.Report{Scope: "a.tf", Orphaned: []model.Record{shown("a")}}, baseline)
	if len(orphaned.Active) != 0 || len(orphaned.Orphaned) != 1 {
		t.Fatalf("union = %+v, want a only as orphaned", orphaned)
	}
	if d := DeltaOf(model.Report{Scope: "a.tf", Active: []model.Record{shown("a")}}, orphaned); len(d.Active) != 1 {
		t.Errorf("a decision active again after being orphaned is news, got %+v", d)
	}
}
