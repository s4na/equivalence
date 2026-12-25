// Command golink resolves function references in a source snapshot.
// Only the standard library and packages supplied on stdin are available.
package main

import (
	"encoding/json"
	"fmt"
	"go/ast"
	"go/build"
	"go/importer"
	"go/parser"
	"go/token"
	"go/types"
	"os"
	"path"
)

type snapshot struct {
	Module string
	Files  map[string]string
}

type resolver struct {
	files    *token.FileSet
	standard types.Importer
	packages map[string][]*ast.File
	checked  map[string]*types.Package
	uses     map[*ast.Ident]types.Object
}

func (r *resolver) Import(name string) (*types.Package, error) {
	if pkg, seen := r.checked[name]; seen {
		if pkg == nil {
			return nil, fmt.Errorf("unavailable package")
		}
		return pkg, nil
	}
	r.checked[name] = nil
	sources, local := r.packages[name]
	if !local {
		if !validPath(name) {
			return nil, fmt.Errorf("invalid import")
		}
		info, err := build.Default.Import(name, "", build.FindOnly)
		if err != nil || !info.Goroot {
			return nil, fmt.Errorf("external dependency")
		}
		p, err := r.standard.Import(name)
		if err == nil {
			r.checked[name] = p
		}
		return p, err
	}
	config := types.Config{Importer: r}
	pkg, err := config.Check(name, r.files, sources, &types.Info{Uses: r.uses})
	if err != nil {
		return nil, err
	}
	r.checked[name] = pkg
	return pkg, nil
}

func validPath(s string) bool {
	if s == "" || s[0] == '/' || path.Clean(s) != s {
		return false
	}
	for _, c := range s {
		if !(c >= 'a' && c <= 'z' || c >= '0' && c <= '9' || c == '/' || c == '_') {
			return false
		}
	}
	return true
}

func main() {
	var in snapshot
	if json.NewDecoder(os.Stdin).Decode(&in) != nil {
		os.Exit(1)
	}
	r := resolver{token.NewFileSet(), importer.Default(), map[string][]*ast.File{}, map[string]*types.Package{}, map[*ast.Ident]types.Object{}}
	for file, src := range in.Files {
		tree, err := parser.ParseFile(r.files, file, src, parser.SkipObjectResolution)
		if err != nil {
			os.Exit(1)
		}
		name := path.Join(in.Module, path.Dir(file))
		r.packages[name] = append(r.packages[name], tree)
	}
	for name := range r.packages {
		_, _ = r.Import(name)
	}
	links := map[string]map[int]string{}
	for id, obj := range r.uses {
		fn, ok := obj.(*types.Func)
		if !ok || fn.Pkg() == nil || fn.Type().(*types.Signature).Recv() != nil {
			continue
		}
		if _, local := r.packages[fn.Pkg().Path()]; !local {
			continue
		}
		pos := r.files.PositionFor(id.Pos(), false)
		if r.checked[path.Join(in.Module, path.Dir(pos.Filename))] == nil {
			continue
		}
		if links[pos.Filename] == nil {
			links[pos.Filename] = map[int]string{}
		}
		links[pos.Filename][pos.Offset] = fn.Pkg().Path() + "." + fn.Name()
	}
	if err := json.NewEncoder(os.Stdout).Encode(links); err != nil {
		os.Exit(1)
	}
}
