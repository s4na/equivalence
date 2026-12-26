# Check HTTP and SMTP deliveries

**English** · [日本語](delivery.ja.md) · [Guides](README.md) · [Overview](../README.md)

Check which webhooks and emails actually reached a test destination.
Equivalence starts private receivers on `127.0.0.1` for each side and runs
a fresh driver process. The receivers never forward requests or mail.
Use trusted test apps with synthetic data. Disable other network destinations,
proxies, redirects, detached tasks and production credentials. The command
does not sandbox your app. Keep the inputs and reports private.

## Try both clients

Use the [development setup](development.md) with Ruby 4.0 and Go 1.26.
From the repository root, save the following as `delivery.json`.
Use new output paths. The [Rails client](../tests/delivery/driver.rb) uses
Action Mailer with SMTP. The [Go client](../tests/delivery/driver.go) sends the
same two deliveries in reverse order.

```json
{
  "input": {"value": "ready"},
  "expected": [
    {"channel": "http", "path": "/notice", "body": "ready"},
    {
      "channel": "smtp",
      "from": "sender@example.invalid",
      "to": ["reader@example.invalid"],
      "subject": "Update",
      "body": "ready"
    }
  ]
}
```

```sh
(
  export BUNDLE_GEMFILE=gemfiles/queues.gemfile BUNDLE_FROZEN=true
  bundle install
  mkdir -p reports
  go build -o reports/client tests/delivery/driver.go
  equiv deliveries --spec delivery.json \
    --left 'bundle exec ruby tests/delivery/driver.rb' \
    --right './reports/client' --json reports/delivery.json
)
```

Expect `match`. To check a duplicate, change the right command to
`'./reports/client duplicate'` and choose another output file.
Expect `different`. The [end-to-end tests](../tests/delivery/check.py)
also exercise two clients omitting the same email, a wrong address, a
changed body or path, silence and late work.

## Connect a driver

1. Read one JSON object from stdin, the `input` field. Configure the actual
   clients to use `EQUIV_HTTP_URL` and the plain SMTP server specified by
   `EQUIV_SMTP_HOST` and `EQUIV_SMTP_PORT`. Both receivers must be reachable.
2. Before business work, send two controls through those clients. POST an
   empty body to `/_equiv/` followed by the value of `EQUIV_DELIVERY_TOKEN`.
   Send a plain email from and to `probe@example.invalid` with that token
   as the subject and `probe` as the body. Wait for acceptance. Send each
   control once per case, outside any [Rails trace](rails.md).
3. Run the operation and await all sends. Flush one JSON line
   `{"delivery":{"token":"…","completed":true}}` with the same token on
   stdout and exit successfully. Report completion only after every client
   has finished. The optional `timeout` in the spec allows 1 to 90 seconds
   for the reply and defaults to 30.
4. For requests or batches that also use MySQL, see
   [record --deliveries](record.md). The driver reports completion.
   Only the receiver supplies delivery evidence.

## Read the result

Each side is checked against the same independent list of up to 256
deliveries. Use `[]` to require silence. Compare fingerprints with repetition
counts, ignoring order. The reports omit addresses, tokens and content.
Fingerprints can still reveal guesses about low-entropy data.

- HTTP checks the POST path including the query and the exact UTF-8 body.
  Send a single Content-Length. Chunked or encoded bodies are unsupported.
  Headers and the original production host are outside this comparison.
- SMTP checks the envelope sender, up to 100 envelope recipients including
  duplicates, the decoded subject and a single plain text body. Newlines
  are normalized and one final newline is optional. Use plain ASCII envelope
  addresses. TLS, authentication, attachments, multipart mail and other
  headers are outside the check.
- Allow up to 1 MiB per HTTP body or SMTP message. For SMTP, use CRLF lines
  and close with QUIT. Unsupported messages or incomplete transfers leave gaps.

Exit 0 means both sides matched the expectations. Exit 1 means at least one
confirmed difference, including a shared omission after successful completion.
An excess receipt remains a difference even if the window is incomplete.
Otherwise a missing control, invalid completion, late traffic or failed driver
leaves the result `unknown` (exit 2). Invalid input also exits 2.
The observation ends after process exit. A successful test covers acceptance
at the configured receiver. It cannot establish delivery to a production
inbox or detect future work outside that window.
