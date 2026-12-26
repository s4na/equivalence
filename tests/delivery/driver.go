// Exercise the real HTTP and SMTP clients against private loopback receivers.
package main

import (
	"encoding/json"
	"fmt"
	"net/http"
	"net/smtp"
	"os"
	"strings"
	"time"
)

func check(err error) {
	if err != nil {
		panic(err)
	}
}

func post(path, body string) {
	url := os.Getenv("EQUIV_HTTP_URL")
	if !strings.HasPrefix(url, "http://127.0.0.1:") {
		panic("expected local receiver")
	}
	client := http.Client{Transport: &http.Transport{}, Timeout: 3 * time.Second}
	res, err := client.Post(url+path, "text/plain", strings.NewReader(body))
	check(err)
	defer res.Body.Close()
	if res.StatusCode != 204 {
		panic("expected acceptance")
	}
}

func mail(from, to, subject, body string) {
	msg := fmt.Sprintf("From: %s\r\nTo: %s\r\nSubject: %s\r\n\r\n%s\r\n", from, to, subject, body)
	check(smtp.SendMail("127.0.0.1:"+os.Getenv("EQUIV_SMTP_PORT"), nil, from, []string{to}, []byte(msg)))
}

func publish(value, mode string) {
	if mode != "drop" {
		mail("sender@example.invalid", "reader@example.invalid", "Update", value)
	}
	if mode == "changed" {
		value += "!"
	}
	path := "/notice"
	if mode == "path" {
		path = "/wrong"
	}
	post(path, value)
	if mode == "duplicate" {
		post(path, value)
	}
}

func main() {
	type payload struct {
		Value  string
		Silent bool
	}
	var input struct {
		payload
		Token string
		Job   *struct {
			ID   string
			Args payload
		}
	}
	check(json.NewDecoder(os.Stdin).Decode(&input))
	if input.Job != nil {
		input.payload = input.Job.Args
	}
	token := os.Getenv("EQUIV_DELIVERY_TOKEN")
	args := os.Args[1:]
	record := len(args) > 0 && args[0] == "record"
	if record {
		args = args[1:]
	}
	mode := strings.Join(args, "")
	if mode != "unconnected" {
		probe := "probe@example.invalid"
		mail(probe, probe, token, "probe")
		post("/_equiv/"+token, "")
	}
	if !input.Silent && mode != "late" {
		publish(input.Value, mode)
	}
	reply := map[string]any{
		"delivery": map[string]any{"token": token, "completed": true},
	}
	if record {
		reply["sql"] = []any{}
		if input.Job != nil {
			reply["token"] = input.Token
			reply["id"] = input.Job.ID
			reply["status"] = "completed"
			reply["jobs"] = []any{}
		} else {
			reply["http"] = map[string]any{"status": 200, "body": map[string]any{}}
		}
	}
	check(json.NewEncoder(os.Stdout).Encode(reply))
	if mode == "late" {
		// The recorder closes stdin after it seals this operation.
		var ignored [1]byte
		os.Stdin.Read(ignored[:])
		publish(input.Value, "")
	}
}
