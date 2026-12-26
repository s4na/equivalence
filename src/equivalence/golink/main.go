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
	Sites  bool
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

// A reassigned parameter or an escaped address cannot establish provenance.
func (r *resolver) mutableBindings() map[types.Object]bool {
	changed := make(map[types.Object]bool)
	mark := func(expr ast.Expr) {
		if id, ok := ast.Unparen(expr).(*ast.Ident); ok && r.uses[id] != nil {
			changed[r.uses[id]] = true
		}
	}
	for _, files := range r.packages {
		for _, file := range files {
			ast.Inspect(file, func(node ast.Node) bool {
				switch n := node.(type) {
				case *ast.AssignStmt:
					for _, lhs := range n.Lhs {
						mark(lhs)
					}
				case *ast.RangeStmt:
					mark(n.Key)
					mark(n.Value)
				case *ast.UnaryExpr:
					if n.Op == token.AND {
						mark(n.X)
					}
				}
				return true
			})
		}
	}
	return changed
}

// site identifies the resolved declaration, never a selector spelling.
// Writer markers distinguish the HTTP boundary from unrelated JSON output.
func (r *resolver) site(obj types.Object) string {
	if obj.Pkg() == nil {
		return ""
	}
	pkg := obj.Pkg().Path()
	target := pkg + "." + obj.Name()
	switch obj := obj.(type) {
	case *types.Func:
		if _, local := r.packages[pkg]; local {
			decl := r.files.PositionFor(obj.Pos(), false)
			return fmt.Sprintf("%s:%d", decl.Filename, decl.Offset)
		}
		if pkg == "database/sql" || pkg == "encoding/json" || pkg == "net/http" {
			return target
		}
	case *types.TypeName:
		if target == "net/http.HandlerFunc" {
			return target
		}
	case *types.Var:
		if target == "io.Discard" {
			return target
		}
		if t, ok := types.Unalias(obj.Type()).(*types.Named); ok && t.Obj().Pkg() != nil &&
			t.Obj().Pkg().Path() == "net/http" && t.Obj().Name() == "ResponseWriter" {
			pos := r.files.PositionFor(obj.Pos(), false)
			return fmt.Sprintf("net/http.ResponseWriter:%s:%d", pos.Filename, pos.Offset)
		}
	}
	return ""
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
	var changed map[types.Object]bool
	if in.Sites {
		changed = r.mutableBindings()
		// An empty map means a checked file without relevant calls. Leave
		// unchecked packages absent so a competing handler cannot disappear.
		for file := range in.Files {
			if r.checked[path.Join(in.Module, path.Dir(file))] != nil {
				links[file] = map[int]string{}
			}
		}
	}
	for id, obj := range r.uses {
		pos := r.files.PositionFor(id.Pos(), false)
		if r.checked[path.Join(in.Module, path.Dir(pos.Filename))] == nil {
			continue
		}
		var target string
		if in.Sites {
			target = r.site(obj)
			if target == "" || changed[obj] {
				continue
			}
		} else {
			fn, ok := obj.(*types.Func)
			if !ok || fn.Pkg() == nil || fn.Type().(*types.Signature).Recv() != nil {
				continue
			}
			if _, local := r.packages[fn.Pkg().Path()]; !local {
				continue
			}
			target = fn.Pkg().Path() + "." + fn.Name()
		}
		if links[pos.Filename] == nil {
			links[pos.Filename] = map[int]string{}
		}
		links[pos.Filename][pos.Offset] = target
	}
	if err := json.NewEncoder(os.Stdout).Encode(links); err != nil {
		os.Exit(1)
	}
}
