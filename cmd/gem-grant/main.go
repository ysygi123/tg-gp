package main

import (
	"bytes"
	"encoding/json"
	"flag"
	"fmt"
	"log"
	"net/http"
	"strings"
	"time"
)

const quantity = "9999"

type apiResponse struct {
	OK    bool   `json:"ok"`
	Msg   string `json:"msg"`
	Items []struct {
		Key string `json:"key"`
		Val string `json:"val"`
	} `json:"items"`
}

func main() {
	baseURL := flag.String("base-url", "http://211.101.236.120:9446", "GM 接口地址")
	dryRun := flag.Bool("dry-run", false, "只列出匹配道具")
	flag.Parse()

	log.SetFlags(0)
	token := "pg0xs2xvGsUGPbAQqcwczGREIgw1Ynk3"
	if token == "" {
		log.Fatal("请设置 GM_TOKEN")
	}
	base := strings.TrimRight(*baseURL, "/")
	client := &http.Client{
		Timeout: 15 * time.Second,
		CheckRedirect: func(*http.Request, []*http.Request) error {
			return http.ErrUseLastResponse
		},
	}

	search, err := post(client, base, "/api/player/search", map[string]string{
		"token": token,
		"kind":  "item",
		"kw":    "宝石",
	})
	if err != nil {
		log.Fatalf("搜索道具失败：%v", err)
	}

	matched := 0
	for _, item := range search.Items {
		if !strings.Contains(item.Val, "阶") || !strings.Contains(item.Val, "宝石") {
			continue
		}
		if item.Key == "" {
			log.Fatalf("道具 %q 缺少 key", item.Val)
		}
		matched++
		if *dryRun {
			fmt.Printf("匹配 %s (%s) × %s\n", item.Val, item.Key, quantity)
			continue
		}
		_, err := post(client, base, "/api/player/op", map[string]string{
			"token": token,
			"type":  "daoju",
			"sel":   item.Key,
			"num":   quantity,
		})
		if err != nil {
			log.Fatalf("发放 %s (%s) 时中止：%v", item.Val, item.Key, err)
		}
		fmt.Printf("已发放 %s (%s) × %s\n", item.Val, item.Key, quantity)
	}
	fmt.Printf("匹配 %d 项\n", matched)
}

func post(client *http.Client, base, path string, payload map[string]string) (apiResponse, error) {
	var result apiResponse
	body, err := json.Marshal(payload)
	if err != nil {
		return result, err
	}
	req, err := http.NewRequest(http.MethodPost, base+path, bytes.NewReader(body))
	if err != nil {
		return result, err
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Accept", "*/*")
	req.Header.Set("Origin", base)
	req.Header.Set("Referer", base+"/gm")

	resp, err := client.Do(req)
	if err != nil {
		return result, err
	}
	defer resp.Body.Close()
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return result, fmt.Errorf("HTTP %s", resp.Status)
	}
	if err := json.NewDecoder(resp.Body).Decode(&result); err != nil {
		return result, fmt.Errorf("解析接口响应：%w", err)
	}
	if !result.OK {
		return result, fmt.Errorf("接口返回失败（ok=false）：%s", result.Msg)
	}
	return result, nil
}
