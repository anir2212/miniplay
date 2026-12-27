package game

import (
	"encoding/json"
	"os"
	"reflect"
	"testing"
)

// The browser computes its own targets and score from web/src/logic.ts and
// submits that score; the server replays the taps and rejects any mismatch. A
// rule changed on one side only would therefore reject honest runs with "score
// mismatch". testdata/rules_golden.json pins both sides: this test checks the Go
// rules against it and web/src/logic.test.ts checks the TypeScript rules.
// Regenerate it with MINIPLAY_UPDATE_GOLDEN=1 only for a deliberate rule change.

const goldenPath = "testdata/rules_golden.json"

type goldenCase struct {
	Game    ID      `json:"game"`
	Seed    string  `json:"seed"`
	Targets []Point `json:"targets"`
	Replays []struct {
		Name  string  `json:"name"`
		Taps  []Point `json:"taps"`
		Score int     `json:"score"`
	} `json:"replays"`
}

// Point is the lower-case JSON shape both languages read.
type Point struct {
	MS int `json:"ms"`
	X  int `json:"x"`
	Y  int `json:"y"`
}

// Run-ID-shaped seeds (22 base64url characters, as token.Issue makes) plus the
// strings the existing tests already use.
var goldenSeeds = []string{"sample", "q3Zx-_9Lm0PpWw2YbC7rTg", "AAAAAAAAAAAAAAAAAAAAAA", "_-_-_-_-_-_-_-_-_-_-_-"}

func goldenReplays(id ID, targets []Target) []struct {
	Name string
	Taps []Point
} {
	window, radius := 110, 220
	if id == Reflex {
		window, radius = 180, 110
	}
	at := func(shiftMS, shiftX int) []Point {
		taps := make([]Point, 0, len(targets))
		for _, t := range targets {
			taps = append(taps, Point{MS: t.MS + shiftMS, X: t.X + shiftX, Y: t.Y})
		}
		return taps
	}
	first := targets[0]
	return []struct {
		Name string
		Taps []Point
	}{
		{"every target exactly", at(0, 0)},
		{"every target at the late window edge", at(window, 0)},
		{"every target one millisecond past the window", at(window+1, 0)},
		{"every target at the radius edge", at(0, radius)},
		{"every target one unit past the radius", at(0, radius+1)},
		{"the first target tapped twice", []Point{{first.MS, first.X, first.Y}, {first.MS, first.X, first.Y}}},
		{"no taps", []Point{}},
	}
}

func buildGolden(t *testing.T) []goldenCase {
	t.Helper()
	var cases []goldenCase
	for _, seed := range goldenSeeds {
		for _, id := range []ID{Rhythm, Reflex} {
			targets, err := Targets(id, seed)
			if err != nil {
				t.Fatal(err)
			}
			c := goldenCase{Game: id, Seed: seed}
			for _, target := range targets {
				c.Targets = append(c.Targets, Point{target.MS, target.X, target.Y})
			}
			for _, r := range goldenReplays(id, targets) {
				taps := make([]Tap, len(r.Taps))
				for i, p := range r.Taps {
					taps[i] = Tap{MS: p.MS, X: p.X, Y: p.Y}
				}
				score, err := Replay(id, seed, taps)
				if err != nil {
					t.Fatalf("%s %s %q: %v", id, seed, r.Name, err)
				}
				c.Replays = append(c.Replays, struct {
					Name  string  `json:"name"`
					Taps  []Point `json:"taps"`
					Score int     `json:"score"`
				}{r.Name, r.Taps, score})
			}
			cases = append(cases, c)
		}
	}
	return cases
}

func TestRulesMatchTheGoldenFixtureSharedWithTheWebClient(t *testing.T) {
	built := buildGolden(t)
	if os.Getenv("MINIPLAY_UPDATE_GOLDEN") == "1" {
		// One case per line keeps a rule change readable in a diff.
		data := []byte("[\n")
		for i, c := range built {
			line, err := json.Marshal(c)
			if err != nil {
				t.Fatal(err)
			}
			data = append(data, line...)
			if i < len(built)-1 {
				data = append(data, ',')
			}
			data = append(data, '\n')
		}
		data = append(data, "]\n"...)
		if err := os.WriteFile(goldenPath, data, 0o644); err != nil {
			t.Fatal(err)
		}
	}
	data, err := os.ReadFile(goldenPath)
	if err != nil {
		t.Fatal(err)
	}
	var stored []goldenCase
	if err := json.Unmarshal(data, &stored); err != nil {
		t.Fatal(err)
	}
	if !reflect.DeepEqual(stored, built) {
		t.Fatal("Go game rules differ from " + goldenPath + "; the web client would now disagree")
	}
	// The fixture must exercise both hits and misses, or a broken replay could still match it.
	hits, misses := 0, 0
	for _, c := range stored {
		for _, r := range c.Replays {
			if r.Score > 0 {
				hits++
			} else {
				misses++
			}
		}
	}
	if hits == 0 || misses == 0 {
		t.Fatalf("fixture has %d scoring and %d zero replays", hits, misses)
	}
}
