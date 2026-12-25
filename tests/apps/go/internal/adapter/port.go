// Package adapter passes storage requests to the isolated integration runner.
package adapter

import (
	"encoding/json"
	"io"
)

type Port struct {
	in  *json.Decoder
	out *json.Encoder
}

func New(in io.Reader, out io.Writer) *Port {
	return &Port{json.NewDecoder(in), json.NewEncoder(out)}
}

func (p *Port) Read(v any) error { return p.in.Decode(v) }
func (p *Port) Send(v any) {
	if err := p.out.Encode(v); err != nil {
		panic(err)
	}
}

func (p *Port) Call(kind string, operation any, dest any, parents ...string) {
	p.Send([]any{kind, operation, parents})
	if err := p.Read(dest); err != nil {
		panic(err)
	}
}
