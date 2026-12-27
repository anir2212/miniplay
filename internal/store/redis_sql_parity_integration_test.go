package store

import (
	"context"
	"net"
	"os"
	"testing"
	"time"

	"github.com/redis/go-redis/v9"
	"miniplay/internal/game"
)

// openTestRedis applies the same opt-in rules as the Redis tests above: an
// explicitly selected, loopback, disposable database 15.
func openTestRedis(t *testing.T) (*Redis, context.Context) {
	t.Helper()
	url := os.Getenv("MINIPLAY_TEST_REDIS_URL")
	if url == "" {
		t.Skip("set MINIPLAY_TEST_REDIS_URL to a disposable loopback Redis database 15")
	}
	opts, err := redis.ParseURL(url)
	if err != nil {
		t.Fatal(err)
	}
	host, _, err := net.SplitHostPort(opts.Addr)
	ip := net.ParseIP(host)
	if err != nil || opts.DB != 15 || (host != "localhost" && (ip == nil || !ip.IsLoopback())) {
		t.Fatal("integration test requires a loopback Redis URL selecting database 15")
	}
	ctx := context.Background()
	cache, err := OpenRedis(ctx, url)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = cache.Client.Close() })
	return cache, ctx
}

func insertScore(t *testing.T, ctx context.Context, db *Postgres, user string, score int, at time.Time) {
	t.Helper()
	_, err := db.Pool.Exec(ctx, `INSERT INTO scores(run_id,user_id,game,score,base_score,multiplier,flag_version,duration_ms,events,submitted_at)
        VALUES($1,$2,'rhythm',$3,$3,1,1,10000,'[]',$4)`, randomID(t, "lb-run"), user, score, at)
	if err != nil {
		t.Fatal(err)
	}
}

// The SQL board answers friends boards and every cache outage, so it must pick
// each player's best run in the period and rank ties exactly as Redis does.
func TestPostgresLeaderboardMatchesRedisBoardIntegration(t *testing.T) {
	db, ctx := openM6(t)
	cache, _ := openTestRedis(t)
	me := randomID(t, "lb-me")
	friendA, friendB, friendC := randomID(t, "lb-fa"), randomID(t, "lb-fb"), randomID(t, "lb-fc")
	stranger, follower := randomID(t, "lb-st"), randomID(t, "lb-fo")
	for _, friend := range []string{friendA, friendB, friendC} {
		if _, err := db.Pool.Exec(ctx, `INSERT INTO friends(user_id,friend_id) VALUES($1,$2)`, me, friend); err != nil {
			t.Fatal(err)
		}
	}
	// Friendship is one-way: someone who lists me is not on my board.
	if _, err := db.Pool.Exec(ctx, `INSERT INTO friends(user_id,friend_id) VALUES($1,$2)`, follower, me); err != nil {
		t.Fatal(err)
	}
	since := time.Date(2039, 5, 2, 0, 0, 0, 0, time.UTC)
	insertScore(t, ctx, db, me, 40, since.Add(time.Hour))
	insertScore(t, ctx, db, friendA, 25, since.Add(time.Hour))
	insertScore(t, ctx, db, friendA, 55, since.Add(2*time.Hour)) // best run counts, not the latest
	insertScore(t, ctx, db, friendA, 30, since.Add(3*time.Hour))
	insertScore(t, ctx, db, friendB, 40, since.Add(time.Hour)) // ties with me
	insertScore(t, ctx, db, friendC, 90, since.Add(-time.Minute))
	insertScore(t, ctx, db, friendC, 10, since)
	insertScore(t, ctx, db, stranger, 99, since.Add(time.Hour))
	insertScore(t, ctx, db, follower, 98, since.Add(time.Hour))

	rows, err := db.Leaderboard(ctx, game.Rhythm, since, me, 0)
	if err != nil {
		t.Fatal(err)
	}
	type entry struct {
		user  string
		score int
	}
	want := []entry{{friendA, 55}, {me, 40}, {friendB, 40}, {friendC, 10}}
	if me < friendB { // equal scores: reverse lexical order, as ZREVRANGE gives
		want[1], want[2] = want[2], want[1]
	}
	got := make([]entry, 0, len(rows))
	for _, row := range rows {
		got = append(got, entry{row.User, row.Score})
	}
	if len(got) != len(want) {
		t.Fatalf("friends board = %v; want %v", got, want)
	}
	for i := range want {
		if got[i] != want[i] {
			t.Fatalf("friends board = %v; want %v", got, want)
		}
	}
	if limited, err := db.Leaderboard(ctx, game.Rhythm, since, me, 2); err != nil || len(limited) != 2 || limited[0].User != friendA {
		t.Fatalf("limit 2 gave %v, %v", limited, err)
	}
	if all, err := db.Leaderboard(ctx, game.Rhythm, time.Time{}, me, 0); err != nil || len(all) != 4 || all[0].User != friendC || all[0].Score != 90 {
		t.Fatalf("all-time friends board = %v, %v", all, err)
	}

	key := "board:rhythm:" + randomID(t, "sql-parity")
	t.Cleanup(func() { _ = cache.Client.Del(context.Background(), key, boardMarker(key)).Err() })
	if err := cache.Backfill(ctx, key, rows); err != nil {
		t.Fatal(err)
	}
	board, err := cache.Board(ctx, key, me)
	if err != nil {
		t.Fatal(err)
	}
	sqlBoard := fromSQLBoard(rows, me)
	if len(board.Leaders) != len(sqlBoard.Leaders) || board.MyRank == nil || *board.MyRank != *sqlBoard.MyRank {
		t.Fatalf("redis board %+v differs from SQL board %+v", board, sqlBoard)
	}
	for i := range board.Leaders {
		if board.Leaders[i] != sqlBoard.Leaders[i] {
			t.Fatalf("redis leaders %v differ from SQL leaders %v", board.Leaders, sqlBoard.Leaders)
		}
	}
}

// fromSQLBoard mirrors the HTTP layer's SQL board shape without importing it.
func fromSQLBoard(rows []Score, user string) Board {
	result := Board{Leaders: make([]Leader, 0, len(rows))}
	for index, row := range rows {
		result.Leaders = append(result.Leaders, Leader{User: row.User, Score: row.Score})
		if row.User == user {
			rank := int64(index + 1)
			result.MyRank = &rank
		}
	}
	return result
}

// The session and score routes rely on this token bucket for per-IP and
// per-user limits; until now only fakes stood in for it.
func TestRedisTokenBucketIntegration(t *testing.T) {
	cache, ctx := openTestRedis(t)
	slow, fast := randomID(t, "bucket-slow"), randomID(t, "bucket-fast")
	t.Cleanup(func() { _ = cache.Client.Del(context.Background(), "rate:"+slow, "rate:"+fast).Err() })
	for i := range 3 {
		if allowed, err := cache.Allow(ctx, slow, 3, 0.001); err != nil || !allowed {
			t.Fatalf("request %d of capacity 3: allowed=%t err=%v", i+1, allowed, err)
		}
	}
	if allowed, err := cache.Allow(ctx, slow, 3, 0.001); err != nil || allowed {
		t.Fatalf("fourth request: allowed=%t err=%v; want refused", allowed, err)
	}
	// A refused request does not spend a token, and other keys are independent.
	if allowed, err := cache.Allow(ctx, fast, 1, 20); err != nil || !allowed {
		t.Fatalf("separate key: allowed=%t err=%v", allowed, err)
	}
	if allowed, err := cache.Allow(ctx, fast, 1, 20); err != nil || allowed {
		t.Fatalf("empty bucket: allowed=%t err=%v; want refused", allowed, err)
	}
	time.Sleep(150 * time.Millisecond) // 20 tokens/s refills one token in 50 ms
	if allowed, err := cache.Allow(ctx, fast, 1, 20); err != nil || !allowed {
		t.Fatalf("after refill: allowed=%t err=%v", allowed, err)
	}
	if ttl, err := cache.Client.TTL(ctx, "rate:"+slow).Result(); err != nil || ttl <= 0 || ttl > 120*time.Second {
		t.Fatalf("bucket TTL=%v err=%v", ttl, err)
	}
}
