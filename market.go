package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"
)

const (
	binanceMarketURL         = "https://fapi.binance.com"
	binanceKlinePath         = "/fapi/v1/klines"
	binanceAccountRatioPath  = "/futures/data/topLongShortAccountRatio"
	binancePositionRatioPath = "/futures/data/topLongShortPositionRatio"
	maxMarketResponseBytes   = 4 << 20
)

var (
	marketSymbol   = regexp.MustCompile(`^[\p{L}\p{N}][\p{L}\p{N}_]*$`)
	klineIntervals = []string{"1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h",
		"6h", "8h", "12h", "1d", "3d", "1w", "1M"}
	ratioPeriods = []string{"5m", "15m", "30m", "1h", "2h", "4h", "6h", "12h", "1d"}
)

type marketClient struct {
	baseURL string
	apiKey  string
	http    *http.Client
}

func newMarketClient(apiKey string) marketClient {
	return marketClient{
		baseURL: binanceMarketURL,
		apiKey:  strings.TrimSpace(apiKey),
		http: &http.Client{
			Timeout: 10 * time.Second,
			CheckRedirect: func(*http.Request, []*http.Request) error {
				return http.ErrUseLastResponse
			},
		},
	}
}

type marketKline struct {
	OpenTime            int64  `json:"open_time"`
	Open                string `json:"open"`
	High                string `json:"high"`
	Low                 string `json:"low"`
	Close               string `json:"close"`
	Volume              string `json:"volume"`
	CloseTime           int64  `json:"close_time"`
	QuoteVolume         string `json:"quote_volume"`
	TradeCount          int64  `json:"trade_count"`
	TakerBuyVolume      string `json:"taker_buy_volume"`
	TakerBuyQuoteVolume string `json:"taker_buy_quote_volume"`
}

func (k *marketKline) UnmarshalJSON(data []byte) error {
	var fields []json.RawMessage
	if err := json.Unmarshal(data, &fields); err != nil {
		return err
	}
	if len(fields) != 12 {
		return errors.New("币安 K 线记录需要 12 列")
	}
	destinations := []any{&k.OpenTime, &k.Open, &k.High, &k.Low, &k.Close, &k.Volume, &k.CloseTime,
		&k.QuoteVolume, &k.TradeCount, &k.TakerBuyVolume, &k.TakerBuyQuoteVolume}
	for i, destination := range destinations {
		if bytes.Equal(fields[i], []byte("null")) {
			return fmt.Errorf("币安 K 线第 %d 列为空", i)
		}
		if err := json.Unmarshal(fields[i], destination); err != nil {
			return fmt.Errorf("币安 K 线第 %d 列：%w", i, err)
		}
	}
	return nil
}

type binanceRatio struct {
	Symbol         string `json:"symbol"`
	Timestamp      int64  `json:"timestamp"`
	LongShortRatio string `json:"longShortRatio"`
	LongShare      string `json:"longAccount"`
	ShortShare     string `json:"shortAccount"`
}

type marketRatio struct {
	Timestamp      int64  `json:"timestamp"`
	LongShortRatio string `json:"long_short_ratio"`
	LongShare      string `json:"long_share"`
	ShortShare     string `json:"short_share"`
}

func (c marketClient) klines(w http.ResponseWriter, r *http.Request) {
	params, err := marketParams(r, "interval", klineIntervals, 500, 1500)
	if err != nil {
		writeJSON(w, http.StatusBadRequest, marketError{Code: "INVALID_QUERY", Message: err.Error()})
		return
	}
	var items []marketKline
	if failure := c.get(r.Context(), binanceKlinePath, params, &items); failure != nil {
		failure.write(w)
		return
	}
	if items == nil {
		invalidMarketData().write(w)
		return
	}
	writeJSON(w, http.StatusOK, struct {
		Symbol   string        `json:"symbol"`
		Interval string        `json:"interval"`
		Items    []marketKline `json:"items"`
	}{params.Get("symbol"), params.Get("interval"), items})
}

func (c marketClient) ratios(path string) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		params, err := marketParams(r, "period", ratioPeriods, 30, 500)
		if err != nil {
			writeJSON(w, http.StatusBadRequest, marketError{Code: "INVALID_QUERY", Message: err.Error()})
			return
		}

		var upstream []binanceRatio
		if failure := c.get(r.Context(), path, params, &upstream); failure != nil {
			failure.write(w)
			return
		}
		if upstream == nil {
			invalidMarketData().write(w)
			return
		}

		symbol := params.Get("symbol")
		items := make([]marketRatio, 0, len(upstream))
		for _, record := range upstream {
			if record.Symbol != symbol || record.Timestamp <= 0 || record.LongShortRatio == "" ||
				record.LongShare == "" || record.ShortShare == "" {
				invalidMarketData().write(w)
				return
			}
			items = append(items, marketRatio{record.Timestamp, record.LongShortRatio, record.LongShare, record.ShortShare})
		}
		writeJSON(w, http.StatusOK, struct {
			Symbol string        `json:"symbol"`
			Period string        `json:"period"`
			Items  []marketRatio `json:"items"`
		}{symbol, params.Get("period"), items})
	}
}

func marketParams(r *http.Request, periodKey string, periods []string, defaultLimit, maxLimit int) (url.Values, error) {
	query, err := url.ParseQuery(r.URL.RawQuery)
	if err != nil {
		return nil, errors.New("无法解析行情查询参数")
	}
	for key, values := range query {
		switch key {
		case "symbol", periodKey, "limit", "start_time", "end_time":
			if len(values) != 1 {
				return nil, fmt.Errorf("参数 %s 只能传入一次", key)
			}
		default:
			return nil, fmt.Errorf("未知行情查询参数 %s", key)
		}
	}

	symbol := strings.TrimSuffix(strings.ToUpper(strings.TrimSpace(query.Get("symbol"))), ".P")
	if !marketSymbol.MatchString(symbol) {
		return nil, errors.New("symbol 需要有效的币安合约标的，例如 BTCUSDT")
	}
	period := query.Get(periodKey)
	if !slices.Contains(periods, period) {
		return nil, fmt.Errorf("%s 必须是支持的周期：%s", periodKey, strings.Join(periods, ", "))
	}

	limit := defaultLimit
	if query.Has("limit") {
		limit, err = strconv.Atoi(query.Get("limit"))
		if err != nil || limit < 1 || limit > maxLimit {
			return nil, fmt.Errorf("limit 必须是 1 至 %d 的整数", maxLimit)
		}
	}
	params := url.Values{"symbol": {symbol}, periodKey: {period}, "limit": {strconv.Itoa(limit)}}
	var times [2]int64
	for i, key := range []string{"start_time", "end_time"} {
		if !query.Has(key) {
			continue
		}
		times[i], err = strconv.ParseInt(query.Get(key), 10, 64)
		if err != nil || times[i] < 0 {
			return nil, fmt.Errorf("%s 需要非负的 Unix 毫秒时间戳", key)
		}
		upstreamKey := []string{"startTime", "endTime"}[i]
		params.Set(upstreamKey, strconv.FormatInt(times[i], 10))
	}
	if query.Has("start_time") && query.Has("end_time") && times[0] > times[1] {
		return nil, errors.New("start_time 必须等于或早于 end_time")
	}
	return params, nil
}

type marketError struct {
	Code           string `json:"code"`
	Message        string `json:"error"`
	UpstreamStatus int    `json:"upstream_status,omitempty"`
	UpstreamCode   *int   `json:"upstream_code,omitempty"`
}

type marketFailure struct {
	status     int
	retryAfter string
	body       marketError
}

func (failure *marketFailure) write(w http.ResponseWriter) {
	if failure.retryAfter != "" {
		w.Header().Set("Retry-After", failure.retryAfter)
	}
	writeJSON(w, failure.status, failure.body)
}

func invalidMarketData() *marketFailure {
	return &marketFailure{status: http.StatusBadGateway, body: marketError{
		Code: "UPSTREAM_INVALID_RESPONSE", Message: "币安行情返回了无效的响应",
	}}
}

func (c marketClient) get(ctx context.Context, path string, params url.Values, destination any) *marketFailure {
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, c.baseURL+path+"?"+params.Encode(), nil)
	if err != nil {
		return marketTransportError(err)
	}
	request.Header.Set("Accept", "application/json")
	if path != binanceKlinePath && c.apiKey != "" {
		request.Header.Set("X-MBX-APIKEY", c.apiKey)
	}
	response, err := c.http.Do(request)
	if err != nil {
		return marketTransportError(err)
	}
	defer response.Body.Close()

	if response.StatusCode != http.StatusOK {
		return marketUpstreamError(response)
	}
	body, err := io.ReadAll(io.LimitReader(response.Body, maxMarketResponseBytes+1))
	if err != nil {
		return marketTransportError(err)
	}
	if len(body) > maxMarketResponseBytes || json.Unmarshal(body, destination) != nil {
		return invalidMarketData()
	}
	return nil
}

func marketTransportError(err error) *marketFailure {
	if errors.Is(err, context.DeadlineExceeded) {
		return &marketFailure{status: http.StatusGatewayTimeout, body: marketError{
			Code: "UPSTREAM_TIMEOUT", Message: "币安行情请求超时",
		}}
	}
	return &marketFailure{status: http.StatusBadGateway, body: marketError{
		Code: "UPSTREAM_UNAVAILABLE", Message: "无法连接币安行情服务",
	}}
}

func marketUpstreamError(response *http.Response) *marketFailure {
	var upstream struct {
		Code *int `json:"code"`
	}
	if err := json.NewDecoder(io.LimitReader(response.Body, 8<<10)).Decode(&upstream); err != nil {
		upstream.Code = nil
	}
	status := response.StatusCode
	failure := &marketFailure{status: http.StatusBadGateway, body: marketError{
		Code: "UPSTREAM_ERROR", Message: "币安行情请求失败", UpstreamStatus: status, UpstreamCode: upstream.Code,
	}}
	authError := upstream.Code != nil && (*upstream.Code == -1002 || *upstream.Code == -2014 || *upstream.Code == -2015)
	switch {
	case status == http.StatusTooManyRequests || status == http.StatusTeapot:
		failure.status = http.StatusTooManyRequests
		failure.body.Code, failure.body.Message = "UPSTREAM_RATE_LIMIT", "币安行情接口限流，请稍后重试"
		failure.retryAfter = response.Header.Get("Retry-After")
	case status == http.StatusUnavailableForLegalReasons:
		failure.status = status
		failure.body.Code, failure.body.Message = "UPSTREAM_RESTRICTED", "币安行情服务限制了此请求"
	case status == http.StatusUnauthorized || authError:
		failure.body.Code, failure.body.Message = "UPSTREAM_AUTH", "币安鉴权失败，请检查服务端 BINANCE_API_KEY 配置"
	case status == http.StatusBadRequest:
		failure.status = status
		failure.body.Code, failure.body.Message = "UPSTREAM_BAD_QUERY", "币安拒绝了查询参数，请检查标的和时间范围"
	case status == http.StatusGatewayTimeout || status == http.StatusRequestTimeout:
		failure.status = http.StatusGatewayTimeout
		failure.body.Code, failure.body.Message = "UPSTREAM_TIMEOUT", "币安行情请求超时"
	}
	return failure
}
