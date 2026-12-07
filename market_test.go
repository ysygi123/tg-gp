package main

import (
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func TestMarketRoutes(t *testing.T) {
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		q := r.URL.Query()
		if r.Method != http.MethodGet || q.Get("symbol") != "BTCUSDT" {
			t.Errorf("unexpected Binance request: %s %s", r.Method, r.URL)
		}
		key := r.Header.Get("X-MBX-APIKEY")
		switch r.URL.Path {
		case binanceKlinePath:
			if key != "" || q.Get("interval") != "1M" || q.Get("limit") != "500" ||
				q.Get("startTime") != "1794009600000" || q.Get("endTime") != "1796688000000" {
				t.Error("unexpected Binance K-line parameters or authentication")
			}
			fmt.Fprint(w, `[[1794009600000,"20.0100","21.00","19.00","20.50","3.000",1796687999999,"60.000",9,"1.000","20.0100","0"]]`)
		case binanceAccountRatioPath, binancePositionRatioPath:
			if key != "test-key" || q.Get("period") != "1h" || q.Get("limit") != "30" {
				t.Error("unexpected Binance ratio parameters or authentication")
			}
			if r.URL.Path == binanceAccountRatioPath {
				fmt.Fprint(w, `[{"symbol":"BTCUSDT","timestamp":1794009600000,"longShortRatio":"1.5000","longAccount":"0.6000","shortAccount":"0.4000"}]`)
			} else {
				fmt.Fprint(w, `[{"symbol":"BTCUSDT","timestamp":1794009600000,"longShortRatio":"0.2500","longAccount":"0.2000","shortAccount":"0.8000"}]`)
			}
		default:
			t.Errorf("unexpected upstream path: %s", r.URL.Path)
			http.NotFound(w, r)
		}
	}))
	defer upstream.Close()
	market := newMarketClient("test-key")
	market.baseURL = upstream.URL
	routes := (&application{market: market}).routes()

	for _, test := range []struct {
		query string
		want  string
	}{
		{
			"klines?symbol=btcusdt.p&interval=1M&start_time=1794009600000&end_time=1796688000000",
			`{"symbol":"BTCUSDT","interval":"1M","items":[{"open_time":1794009600000,"open":"20.0100","high":"21.00","low":"19.00","close":"20.50","volume":"3.000","close_time":1796687999999,"quote_volume":"60.000","trade_count":9,"taker_buy_volume":"1.000","taker_buy_quote_volume":"20.0100"}]}`,
		},
		{
			"top-long-short-account-ratio?symbol=BTCUSDT&period=1h",
			`{"symbol":"BTCUSDT","period":"1h","items":[{"timestamp":1794009600000,"long_short_ratio":"1.5000","long_share":"0.6000","short_share":"0.4000"}]}`,
		},
		{
			"top-long-short-position-ratio?symbol=BTCUSDT&period=1h",
			`{"symbol":"BTCUSDT","period":"1h","items":[{"timestamp":1794009600000,"long_short_ratio":"0.2500","long_share":"0.2000","short_share":"0.8000"}]}`,
		},
	} {
		t.Run(test.query, func(t *testing.T) {
			reply := httptest.NewRecorder()
			routes.ServeHTTP(reply, httptest.NewRequest(http.MethodGet, "/api/market/"+test.query, nil))
			if got := strings.TrimSpace(reply.Body.String()); reply.Code != http.StatusOK || got != test.want {
				t.Fatalf("HTTP %d, got %s; want %s", reply.Code, got, test.want)
			}
		})
	}

	doc := httptest.NewRecorder()
	routes.ServeHTTP(doc, httptest.NewRequest(http.MethodGet, "/api/market/openapi.json", nil))
	var contract struct {
		Paths map[string]json.RawMessage `json:"paths"`
	}
	if err := json.Unmarshal(doc.Body.Bytes(), &contract); doc.Code != http.StatusOK || err != nil || len(contract.Paths) != 3 {
		t.Fatalf("invalid OpenAPI response: HTTP %d, parse error %v", doc.Code, err)
	}
}

func TestMarketRejectsInvalidQueryBeforeContactingBinance(t *testing.T) {
	// A zero client makes any unintended upstream call fail the test.
	routes := (&application{}).routes()
	for _, query := range []string{
		"klines?interval=1h",
		"klines?symbol=BTCUSDT&interval=1H",
		"klines?symbol=BTCUSDT&interval=1h&limit=1501",
		"klines?symbol=BTCUSDT&interval=1h&limit=1&limit=2",
		"klines?symbol=BTCUSDT&interval=1h&start_time=10&end_time=9",
		"top-long-short-account-ratio?symbol=BTCUSDT&period=1m",
		"top-long-short-position-ratio?symbol=BTCUSDT&period=1h&limit=501",
	} {
		t.Run(query, func(t *testing.T) {
			reply := httptest.NewRecorder()
			routes.ServeHTTP(reply, httptest.NewRequest(http.MethodGet, "/api/market/"+query, nil))
			var outcome marketError
			if err := json.Unmarshal(reply.Body.Bytes(), &outcome); err != nil || reply.Code != http.StatusBadRequest || outcome.Code != "INVALID_QUERY" {
				t.Fatalf("unexpected response: HTTP %d %s", reply.Code, reply.Body.String())
			}
		})
	}
}

func TestMarketUpstreamFailures(t *testing.T) {
	for _, test := range []struct {
		name, payload, code string
		upstream, expected  int
	}{
		{"rate-limit", `{"code":-1003}`, "UPSTREAM_RATE_LIMIT", 429, 429},
		{"ip-ban", `{"code":-1003}`, "UPSTREAM_RATE_LIMIT", 418, 429},
		{"auth", `{"code":-2015}`, "UPSTREAM_AUTH", 400, 502},
		{"invalid-symbol", `{"code":-1121}`, "UPSTREAM_BAD_QUERY", 400, 400},
		{"restrictions", `{"msg":"restricted"}`, "UPSTREAM_RESTRICTED", 451, 451},
		{"timeout", ``, "UPSTREAM_TIMEOUT", 504, 504},
		{"short-tuple", `[[1794009600000,"20.0100"]]`, "UPSTREAM_INVALID_RESPONSE", 200, 502},
		{"null-response", `null`, "UPSTREAM_INVALID_RESPONSE", 200, 502},
	} {
		t.Run(test.name, func(t *testing.T) {
			upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
				if test.expected == http.StatusTooManyRequests {
					w.Header().Set("Retry-After", "15")
				}
				w.WriteHeader(test.upstream)
				fmt.Fprint(w, test.payload)
			}))
			defer upstream.Close()
			market := newMarketClient("")
			market.baseURL = upstream.URL
			reply := httptest.NewRecorder()
			market.klines(reply, httptest.NewRequest(http.MethodGet, "/api/market/klines?symbol=BTCUSDT&interval=1h", nil))

			var outcome marketError
			if err := json.Unmarshal(reply.Body.Bytes(), &outcome); err != nil || reply.Code != test.expected || outcome.Code != test.code {
				t.Fatalf("unexpected response: HTTP %d %s", reply.Code, reply.Body.String())
			}
			if test.upstream != http.StatusOK && outcome.UpstreamStatus != test.upstream {
				t.Fatalf("missing upstream status: %s", reply.Body.String())
			}
			if test.expected == http.StatusTooManyRequests && reply.Header().Get("Retry-After") != "15" {
				t.Fatal("missing upstream Retry-After")
			}
		})
	}
}
