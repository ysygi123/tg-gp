package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math"
	"regexp"
	"strconv"
	"strings"
	"time"
)

type telegramExport struct {
	ID       int64             `json:"id"`
	Messages []json.RawMessage `json:"messages"`
}

type telegramMessage struct {
	ID      int             `json:"id"`
	Type    string          `json:"type"`
	Date    string          `json:"date"`
	ReplyTo int             `json:"reply_to_message_id"`
	Text    json.RawMessage `json:"text"`
}

type passCount struct {
	Passed int `json:"passed"`
	Total  int `json:"total"`
}

type signal struct {
	id        int
	date      time.Time
	raw       json.RawMessage
	name      string
	sequence  string
	technical string
	tp        [3]string
	targets   outcome
	entry     string
	stop      string
}

type outcome uint8

const (
	hitTP1 outcome = 1 << iota
	hitTP2
	hitTP3
	hitStop
	cancelled
	allTargets
)

type reply struct {
	parentID int
	status   outcome
}

type importBatch struct {
	signals []signal
	replies []reply
	total   int
}

const number = `[+-]?[0-9]+(?:\.[0-9]+)?`
const passCountPattern = `[\s\p{Z}]*[（(][\s\p{Z}]*([0-9]+)[\s\p{Z}]*/[\s\p{Z}]*([0-9]+)[\s\p{Z}]*[）)]`

var (
	signalHeader = regexp.MustCompile(`^[^\p{L}\p{N}]*做[多空][ \t]*([A-Za-z0-9][A-Za-z0-9._/\-]{0,63})[ \t]*$`)
	entryLine    = regexp.MustCompile(`(?m)^入场[：:][ \t]*(` + number + `)`)
	stopLine     = regexp.MustCompile(`(?m)^(?:📛\x{FE0F}?)?止损[：:][ \t]*(` + number + `)`)
	targetLine   = regexp.MustCompile(`(?m)^🎯\x{FE0F}?[ \t]*(` + number + `)`)
	scoreLine    = regexp.MustCompile(`评分[：: \t]*(` + number + `)`)
	rulePass     = regexp.MustCompile(`规则通过` + passCountPattern)
	modelPass    = regexp.MustCompile(`模型通过` + passCountPattern)

	replyTicker = regexp.MustCompile(`^#[^ \t]+[ \t]+`)
	targetReply = regexp.MustCompile(`(?i)^take[- ]profit target ([123])\b`)
	englishStop = regexp.MustCompile(`(?i)^stop[- ]loss\b(?:[ \t]+(?:target|hit|achieved|triggered)\b)*[ \t.!✅⛔❌🛑🚫\x{FE0F}]*$`)
	cancelReply = regexp.MustCompile(`(?i)^cancell?ed\b`)
	chineseStop = regexp.MustCompile(`^(?:已触发止损|触发止损|已触达止损|触达止损|已止损|止损触发|止损已触发|止损)[ \t。！!✅⛔❌🛑🚫\x{FE0F}]*$`)
)

func readExport(reader io.Reader, location *time.Location) (importBatch, error) {
	var batch importBatch
	var export telegramExport
	decoder := json.NewDecoder(reader)
	if err := decoder.Decode(&export); err != nil {
		return batch, fmt.Errorf("无法读取导出 JSON：%w", err)
	}
	if err := decoder.Decode(new(any)); err != io.EOF {
		if err != nil {
			return batch, fmt.Errorf("导出 JSON 末尾格式错误：%w", err)
		}
		return batch, errors.New("文件中只能包含一个 Telegram 导出对象")
	}
	if export.Messages == nil {
		return batch, errors.New("导出 JSON 需要包含 messages 数组")
	}
	if export.ID != exportChannelID {
		return batch, errors.New("请选择 Premium 策略频道的导出，其他频道的消息 ID 可能重复")
	}

	batch.total = len(export.Messages)
	for _, raw := range export.Messages {
		var message telegramMessage
		if err := json.Unmarshal(raw, &message); err != nil {
			return batch, fmt.Errorf("无法读取导出消息：%w", err)
		}
		if message.Type != "message" {
			continue
		}
		text, err := telegramText(message.Text)
		if err != nil {
			return batch, fmt.Errorf("消息 %d 的文本格式错误：%w", message.ID, err)
		}
		if message.ReplyTo != 0 {
			if status := replyStatus(text); status != 0 {
				batch.replies = append(batch.replies, reply{message.ReplyTo, status})
			}
			continue
		}

		first, _, _ := strings.Cut(text, "\n")
		header := signalHeader.FindStringSubmatch(strings.TrimSpace(first))
		if header == nil {
			continue
		}

		record, err := parseSignal(message, raw, header[1], text, location)
		if err != nil {
			return batch, fmt.Errorf("消息 %d：%w", message.ID, err)
		}
		batch.signals = append(batch.signals, record)
	}
	return batch, nil
}

func telegramText(raw json.RawMessage) (string, error) {
	if len(raw) == 0 || bytes.Equal(raw, []byte("null")) {
		return "", nil
	}
	if raw[0] == '"' {
		var text string
		err := json.Unmarshal(raw, &text)
		return text, err
	}

	var parts []json.RawMessage
	if err := json.Unmarshal(raw, &parts); err != nil {
		return "", err
	}
	var text strings.Builder
	for _, part := range parts {
		if part[0] == '"' {
			var plain string
			if err := json.Unmarshal(part, &plain); err != nil {
				return "", err
			}
			text.WriteString(plain)
			continue
		}
		var entity struct {
			Text string `json:"text"`
		}
		if err := json.Unmarshal(part, &entity); err != nil {
			return "", err
		}
		text.WriteString(entity.Text)
	}
	return text.String(), nil
}

func telegramMessageText(raw json.RawMessage) (string, error) {
	if len(raw) > 0 && raw[0] == '{' {
		var message telegramMessage
		if err := json.Unmarshal(raw, &message); err != nil {
			return "", err
		}
		raw = message.Text
	}
	return telegramText(raw)
}

func telegramPassCounts(raw json.RawMessage) (rule, model *passCount) {
	text, err := telegramMessageText(raw)
	if err != nil {
		return nil, nil
	}
	return parsePassCount(rulePass.FindStringSubmatch(text)), parsePassCount(modelPass.FindStringSubmatch(text))
}

func parsePassCount(match []string) *passCount {
	if match == nil {
		return nil
	}
	passed, passedErr := strconv.Atoi(match[1])
	total, totalErr := strconv.Atoi(match[2])
	if passedErr != nil || totalErr != nil || total == 0 || passed > total {
		return nil
	}
	return &passCount{Passed: passed, Total: total}
}

func telegramDirection(raw json.RawMessage) string {
	text, err := telegramMessageText(raw)
	if err != nil {
		return ""
	}
	return directionFromText(text)
}

func directionFromText(text string) string {
	first, _, _ := strings.Cut(text, "\n")
	long := strings.Contains(first, "做多")
	short := strings.Contains(first, "做空")
	if long && !short {
		return "long"
	}
	if short && !long {
		return "short"
	}
	return ""
}

func strategyFromText(text string, targetCount int) string {
	for _, line := range strings.Split(text, "\n") {
		switch strings.TrimSpace(line) {
		case "震荡策略":
			return "range"
		case "趋势策略":
			return "trend"
		}
	}
	switch targetCount {
	case 2:
		return "range"
	case 3:
		return "trend"
	}
	return ""
}

func parseSignal(message telegramMessage, raw json.RawMessage, name, text string, location *time.Location) (signal, error) {
	if message.ID <= 0 || message.ID > math.MaxInt32 {
		return signal{}, errors.New("Telegram 消息 ID 超出有效范围")
	}
	stamp, err := time.ParseInLocation("2006-01-02T15:04:05", message.Date, location)
	if err != nil || stamp.Year() < 1000 {
		return signal{}, errors.New("无效的消息日期时间")
	}
	entry := entryLine.FindStringSubmatch(text)
	stop := stopLine.FindStringSubmatch(text)
	targets := targetLine.FindAllStringSubmatch(text, -1)
	scores := scoreLine.FindAllStringSubmatch(text, -1)
	if entry == nil || stop == nil || len(targets) == 0 || len(targets) > 3 || len(scores) != 2 {
		return signal{}, errors.New("策略需要包含入场、止损、1 至 3 个止盈点和两个评分")
	}

	record := signal{
		id: message.ID, date: stamp, raw: raw, name: strings.TrimSuffix(name, ".P"),
		entry: entry[1], stop: stop[1], sequence: scores[0][1], technical: scores[1][1],
		tp: [3]string{"0", "0", "0"},
	}
	for i, match := range targets {
		record.tp[i] = match[1]
		record.targets |= hitTP1 << i
	}
	return record, nil
}

func replyStatus(text string) outcome {
	first, rest, _ := strings.Cut(text, "\n")
	first = replyTicker.ReplaceAllString(strings.TrimSpace(first), "")
	first = strings.TrimSpace(first)
	if match := targetReply.FindStringSubmatch(first); match != nil {
		return hitTP1 << (match[1][0] - '1')
	}

	switch {
	case strings.HasPrefix(strings.ToLower(first), "all targets achieved"):
		return allTargets
	case strings.Contains(first, "全目标止盈"):
		return allTargets
	case strings.HasPrefix(first, "🏷") && strings.Contains(first, "PREMIUM"):
		headline, _, _ := strings.Cut(rest, "\n")
		if strings.HasPrefix(headline, "💵") && strings.Contains(headline, "全目标止盈") {
			return allTargets
		}
	case englishStop.MatchString(first) || chineseStop.MatchString(first):
		return hitStop
	case cancelReply.MatchString(first):
		return cancelled
	}
	return 0
}
