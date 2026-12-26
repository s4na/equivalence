// Command rewrite prepares a Go test overlay from local sources without editing them.
package main

import (
	"encoding/json"
	"fmt"
	"go/ast"
	"go/parser"
	"go/token"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
)

type edit struct {
	at int
	s  string
}
type rewriter struct {
	fs      *token.FileSet
	path    string
	src     []byte
	edits   []edit
	imports map[string]string
	rebound map[*ast.Object]bool
}

func (r *rewriter) offset(p token.Pos) int       { return r.fs.PositionFor(p, false).Offset }
func (r *rewriter) insert(p token.Pos, s string) { r.edits = append(r.edits, edit{r.offset(p), s}) }
func (r *rewriter) text(n ast.Node) string       { return string(r.src[r.offset(n.Pos()):r.offset(n.End())]) }

// Parser objects distinguish shadowed locals. References to package state,
// import names and selector fields are not local definitions.
func root(expr ast.Expr) *ast.Ident {
	switch v := expr.(type) {
	case *ast.Ident:
		return v
	case *ast.SelectorExpr:
		return root(v.X)
	case *ast.IndexExpr:
		return root(v.X)
	case *ast.StarExpr:
		return root(v.X)
	}
	return nil
}

func (r *rewriter) mark(at token.Pos, phase string, n ast.Node, label string, ids []*ast.Ident) {
	parts := []string{strconv.Quote(r.path), strconv.Itoa(r.fs.PositionFor(n.Pos(), false).Line), strconv.Quote(phase), strconv.Quote(label)}
	seen := map[string]bool{}
	for _, id := range ids {
		if id == nil || id.Name == "_" || seen[id.Name] || id.Obj == nil || id.Obj.Kind != ast.Var {
			continue
		}
		seen[id.Name] = true
		key := fmt.Sprintf("%s@%d", id.Name, r.offset(id.Obj.Pos()))
		parts = append(parts, strconv.Quote(key), id.Name)
	}
	r.insert(at, ";eqtrace.Mark("+strings.Join(parts, ",")+");")
}

func (r *rewriter) enter(body *ast.BlockStmt, params *ast.FieldList, name string) {
	if body == nil {
		return
	}
	var ids []*ast.Ident
	if params != nil {
		for _, f := range params.List {
			ids = append(ids, f.Names...)
		}
	}
	r.mark(body.Lbrace+1, "enter", body, name, ids)
	r.insert(body.Lbrace+1, "defer eqtrace.Leave();")
}

// Parse only direct imports and stable aliases. Parser objects distinguish
// shadowed locals from identifiers that name imported packages.
func (r *rewriter) inputs(tree *ast.File) {
	r.imports = map[string]string{}
	for _, spec := range tree.Imports {
		path, _ := strconv.Unquote(spec.Path.Value)
		name := filepath.Base(path)
		if spec.Name != nil {
			name = spec.Name.Name
		}
		r.imports[name] = path
	}
	r.rebound = map[*ast.Object]bool{}
	rebind := func(x ast.Expr, decl ast.Node) {
		if id, ok := ast.Unparen(x).(*ast.Ident); ok && id.Obj != nil && id.Obj.Decl != decl {
			r.rebound[id.Obj] = true
		}
	}
	ast.Inspect(tree, func(n ast.Node) bool {
		switch s := n.(type) {
		case *ast.AssignStmt:
			for _, lhs := range s.Lhs {
				rebind(lhs, s)
			}
		case *ast.RangeStmt:
			rebind(s.Key, s)
			rebind(s.Value, s)
		case *ast.UnaryExpr:
			if s.Op == token.AND {
				rebind(s.X, nil)
			}
		}
		return true
	})
}

func (r *rewriter) imported(sel *ast.SelectorExpr, path string) bool {
	id, ok := sel.X.(*ast.Ident)
	return ok && id.Obj == nil && r.imports[id.Name] == path
}

func (r *rewriter) queryValues(x ast.Expr) bool {
	switch v := ast.Unparen(x).(type) {
	case *ast.Ident:
		if v.Obj == nil || r.rebound[v.Obj] {
			return false
		}
		decl, ok := v.Obj.Decl.(*ast.AssignStmt)
		return ok && len(decl.Lhs) == 1 && len(decl.Rhs) == 1 && r.queryValues(decl.Rhs[0])
	case *ast.CallExpr:
		query, ok := v.Fun.(*ast.SelectorExpr)
		if !ok || query.Sel.Name != "Query" {
			return false
		}
		field, ok := query.X.(*ast.SelectorExpr)
		if !ok || field.Sel.Name != "URL" {
			return false
		}
		req, ok := field.X.(*ast.Ident)
		if !ok || req.Obj == nil || r.rebound[req.Obj] {
			return false
		}
		param, ok := req.Obj.Decl.(*ast.Field)
		if !ok {
			return false
		}
		ptr, ok := param.Type.(*ast.StarExpr)
		if !ok {
			return false
		}
		typ, ok := ptr.X.(*ast.SelectorExpr)
		return ok && typ.Sel.Name == "Request" && r.imported(typ, "net/http")
	}
	return false
}

func (r *rewriter) input(call *ast.CallExpr) {
	sel, ok := call.Fun.(*ast.SelectorExpr)
	if !ok {
		return
	}
	switch {
	case sel.Sel.Name == "Get" && r.queryValues(sel.X):
		r.insert(sel.X.Pos(), "eqtrace.Query(")
		r.insert(sel.X.End(), ")")
	case r.imported(sel, "strconv"):
		switch sel.Sel.Name {
		case "ParseInt":
			r.insert(sel.Pos(), "eqtrace.Integer(")
		case "Atoi", "ParseBool":
			r.insert(sel.Pos(), "eqtrace.Convert("+strconv.Quote(sel.Sel.Name)+",")
		default:
			return
		}
		r.insert(sel.End(), ")")
	}
}

// Wrap a real argument, so short-circuited calls do not emit an operation.
// Generic identity preserves the argument's type and evaluates it once.
func (r *rewriter) boundary(call *ast.CallExpr) {
	sel, ok := call.Fun.(*ast.SelectorExpr)
	if !ok || len(call.Args) == 0 {
		return
	}
	receiver := strings.ToLower(r.path + " " + r.text(sel.X))
	method := sel.Sel.Name
	var kind string
	index := 0
	switch method {
	case "QueryContext", "QueryRowContext", "ExecContext":
		kind = "mysql"
		index = 1
	case "Query", "QueryRow", "Exec":
		if strings.Contains(receiver, "mysql") || strings.HasSuffix(receiver, "db") {
			kind = "mysql"
		}
	case "Search", "Msearch", "Bulk", "Index":
		if strings.Contains(receiver, "opensearch") || strings.Contains(receiver, "elastic") || strings.Contains(receiver, "solr") {
			kind = "search"
		}
	case "Get", "Set", "Del", "SetEX", "HGet", "HSet":
		if method == "Get" && r.queryValues(sel.X) {
			return
		}
		if strings.Contains(receiver, "redis") {
			kind = "redis:" + strings.ToUpper(method)
			if len(call.Args) > 1 && (r.text(call.Args[0]) == "ctx" || strings.HasSuffix(r.text(call.Args[0]), ".Context()")) {
				index = 1
			}
		} else if strings.Contains(receiver, "cache") {
			kind = "cache"
		}
	}
	if kind == "" || index >= len(call.Args) || call.Ellipsis.IsValid() && index == len(call.Args)-1 {
		return
	}
	arg := call.Args[index]
	if r.text(arg) == "nil" {
		return
	}
	r.insert(arg.Pos(), "eqtrace.Observe("+strconv.Quote(kind)+",")
	r.insert(arg.End(), ")")
}

func (r *rewriter) statement(n ast.Stmt) {
	var read []ast.Node
	var defined []*ast.Ident
	code := r.text(n)
	phase := "step"
	switch s := n.(type) {
	case *ast.AssignStmt:
		for _, expr := range s.Rhs {
			read = append(read, expr)
		}
		for _, expr := range s.Lhs {
			defined = append(defined, root(expr))
			if _, isName := expr.(*ast.Ident); !isName || s.Tok != token.DEFINE && s.Tok != token.ASSIGN {
				read = append(read, expr)
			}
		}
	case *ast.ReturnStmt:
		read = []ast.Node{s}
		phase = "return"
	case *ast.ExprStmt:
		read = []ast.Node{s.X}
	case *ast.IfStmt:
		phase = "branch"
		code = string(r.src[r.offset(s.Pos()):r.offset(s.Body.Pos())])
		if s.Init != nil {
			read = []ast.Node{s.Init}
		} else {
			read = []ast.Node{s.Cond}
		}
	case *ast.DeclStmt:
		decl, ok := s.Decl.(*ast.GenDecl)
		if !ok || decl.Tok != token.VAR {
			return
		}
		for _, spec := range decl.Specs {
			x := spec.(*ast.ValueSpec)
			defined = append(defined, x.Names...)
			for _, v := range x.Values {
				read = append(read, v)
			}
		}
	default:
		return
	}
	var ids []*ast.Ident
	for _, expr := range read {
		ast.Inspect(expr, func(m ast.Node) bool {
			switch v := m.(type) {
			case *ast.FuncLit, *ast.FuncType, *ast.StructType:
				return false
			case *ast.SelectorExpr:
				ids = append(ids, root(v.X))
			case *ast.Ident:
				if v.Obj != nil && v.Obj.Pos() < n.Pos() {
					ids = append(ids, v)
				}
			case *ast.UnaryExpr:
				if v.Op == token.AND {
					if id := root(v.X); id != nil && id.Obj != nil && id.Obj.Pos() < n.Pos() {
						defined = append(defined, id)
					}
				}
			case *ast.CallExpr:
				r.boundary(v)
				// Attach the actual query for generated clients using named SQL constants.
				if sel, ok := v.Fun.(*ast.SelectorExpr); ok && strings.HasPrefix(sel.Sel.Name, "Query") {
					for _, arg := range v.Args {
						if id, ok := arg.(*ast.Ident); ok && id.Obj != nil && id.Obj.Kind == ast.Con {
							if spec, ok := id.Obj.Decl.(*ast.ValueSpec); ok && len(spec.Values) == 1 {
								code += " " + r.text(spec.Values[0])
							}
						}
					}
				}
			}
			return true
		})
	}
	// Short declarations inside an if initializer are out of scope afterwards.
	if phase == "return" || phase == "branch" && n.(*ast.IfStmt).Else != nil {
		defined = nil
	}
	if len(code) > 4096 {
		code = code[:4096]
	}
	r.mark(n.Pos(), phase, n, code, ids)
	if len(defined) > 0 {
		r.mark(n.End(), "bind", n, "", defined)
	}
}

func instrument(file, dir, module string) (string, error) {
	src, err := os.ReadFile(file)
	if err != nil {
		return "", err
	}
	r := rewriter{fs: token.NewFileSet(), path: file, src: src}
	tree, err := parser.ParseFile(r.fs, file, src, 0)
	if err != nil {
		return "", err
	}
	r.inputs(tree)
	ast.Inspect(tree, func(n ast.Node) bool {
		switch s := n.(type) {
		case *ast.CallExpr:
			r.input(s)
		case *ast.FuncDecl:
			r.enter(s.Body, s.Type.Params, s.Name.Name)
		case *ast.FuncLit:
			r.enter(s.Body, s.Type.Params, "closure")
		case *ast.BlockStmt:
			for _, stmt := range s.List {
				r.statement(stmt)
			}
		case *ast.CaseClause:
			for _, stmt := range s.Body {
				r.statement(stmt)
			}
		}
		return true
	})
	if len(r.edits) == 0 {
		return "", nil
	}
	r.insert(tree.Name.End(), ";import eqtrace "+strconv.Quote(module+"/"+dir+"/probe")+";")
	sort.SliceStable(r.edits, func(i, j int) bool { return r.edits[i].at < r.edits[j].at })
	var out strings.Builder
	p := 0
	for _, e := range r.edits {
		out.Write(src[p:e.at])
		out.WriteString(e.s)
		p = e.at
	}
	out.Write(src[p:])
	dest := filepath.Join(dir, "overlay", file)
	if err := os.MkdirAll(filepath.Dir(dest), 0700); err != nil {
		return "", err
	}
	return dest, os.WriteFile(dest, []byte(out.String()), 0600)
}

func main() {
	dir, module := os.Args[1], os.Args[2]
	files := map[string]string{}
	err := filepath.WalkDir(".", func(path string, d os.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if d.IsDir() {
			if path != "." && (strings.HasPrefix(d.Name(), ".") || d.Name() == "vendor" || d.Name() == "testdata" || d.Name() == "node_modules" || d.Name() == dir) {
				return filepath.SkipDir
			}
			if path != "." {
				if _, err := os.Stat(filepath.Join(path, "go.mod")); err == nil {
					return filepath.SkipDir
				}
			}
			return nil
		}
		if !d.Type().IsRegular() || !strings.HasSuffix(path, ".go") || strings.HasSuffix(path, "_test.go") {
			return nil
		}
		dest, err := instrument(path, dir, module)
		if dest != "" {
			files[path] = dest
		}
		return err
	})
	if err != nil {
		panic(err)
	}
	if err = json.NewEncoder(os.Stdout).Encode(files); err != nil {
		panic(err)
	}
}
