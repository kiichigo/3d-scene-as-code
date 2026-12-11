"""Recursive-descent parser.

Grammar (v0.6):

  program    := (import | compound)* scene?
  import     := 'import' STRING ';'   (path relative to this file)
  compound   := 'compound' IDENT '(' ports? ')' '->' '(' ports? ')' '{' stmt* '}'
  ports      := IDENT ':' type (',' IDENT ':' type)*
  type       := 'f32' | 'i32' | 'bool' | 'vec3' | 'mat4' | 'frame' | 'quat'
              | 'instances' | 'splats' | 'geometry' | 'field' | 'prototypes'
              | 'shape' | 'path'
                -- quat (v1.04): a unit quaternion (x, y, z, w), a
                   rotation the author holds as a value; unit by
                   construction (no raw component constructor), so
                   slerp / log / exp blends can be written in scene
                   code instead of only inside keyframe builtins
                -- frame (v0.60): a rigid connection frame (origin
                   + orthonormal axes, +Z front / +Y up), a type
                   distinct from the general mat4 transform so a
                   scaled/sheared part transform cannot be wired
                   into a connection port
                -- shape (v0.51) / path (v0.52): a shape name /
                   provenance path as a value; built only from a
                   string literal, passed through ports, compared
                   with == / !=; no string operations, and the two
                   types do not mix (a shape is one segment, a
                   path is segments joined by '/')
              | ('f32' | 'i32' | 'vec3' | 'mat4' | 'quat') '[]'
                -- array of scalars/vectors/matrices (v0.27, i32
                   element v0.34, quat element v1.16 for key poses);
                   element types are numeric only
  scene      := 'scene' ('(' scene_params? ')')? '{' scene_stmt* '}'
  scene_params := scene_param (',' scene_param)*
  scene_param  := IDENT ':' 'f32'              -- first only, no default:
                   the evaluation time, an explicit input (v0.6)
                | IDENT ':' ('f32'|'i32'|'bool'|'vec3') '=' literal
                   ('in' '[' NUMBER ',' NUMBER ']')?
                -- a typed host input (v0.64): the literal default is
                   mandatory (the scene boundary is a host, unlike a
                   compound call site in the text, so compound ports
                   keep the no-defaults rule); the optional range
                   (f32/i32 only) is host metadata and a validation
                   bound for supplied values. Static scenes omit the
                   parameter list entirely
  stmt       := 'let' IDENT (':' type)? '=' expr ';'
                -- optional type annotation (v1.33): the expected
                   type for the right-hand side, so
                   `let cols: i32 = 9;` binds i32 (an unannotated
                   let has no expected type and `9` is f32).
                   Single-name lets only, not destructuring
              | 'require' STRING? expr ';'
                -- compound precondition (v0.43): silent when it
                   holds; on failure prints one require FAIL line
                   per site (label + operand values for a top-level
                   comparison) and the run exits nonzero
              | 'return' expr ';'
              | 'return' '(' ret (',' ret)* ')' ';'
  ret        := expr | IDENT ':' expr
                -- named return (v0.25): binds to the compound output
                   port of that name; positional values come first
                   and fill ports in declaration order (mirror of
                   named arguments)
  scene_stmt := 'let' IDENT (':' type)? '=' expr ';'
              | 'instance' STRING? expr ';'
              | 'instanced' expr 'with' expr ';'
                (emit an instances value with a prototypes table
                as a shared-representation block, v0.98)
              | 'splats' expr ';'   (emit a Gaussian set, v0.10)
              | 'geometry' STRING? expr ';'  (emit a mesh, v0.12)
              | 'output' STRING? expr ';'   (optional name, v1.25;
                a lone string is still a shape/path value output)
              | 'assert' STRING? expr ';'   (optional label)
              | 'note' STRING STRING ';'          (key, text; v0.39)
              | 'note' STRING STRING STRING ';'   (target path, key, text)
              | 'for' IDENT 'in' 'range' '(' expr ')' '{' scene_stmt* '}'
  expr       := or_expr
  or_expr    := and_expr ('||' and_expr)*
  and_expr   := eq_expr ('&&' eq_expr)*
  eq_expr    := cmp_expr (('=='|'!=') cmp_expr)*
  cmp_expr   := add_expr (('<'|'<='|'>'|'>=') add_expr)*
  add_expr   := mul_expr (('+'|'-') mul_expr)*
  mul_expr   := unary (('*'|'/'|'%') unary)*  -- % is i32 remainder
  unary      := ('-'|'!') unary | postfix
  postfix    := primary ('.' IDENT)*
  primary    := NUMBER | 'true' | 'false'
              | IDENT ('(' args? ')')?
  args       := arg (',' arg)*
  arg        := expr | IDENT ':' expr
                -- named argument (v0.18): binds to the compound input
                   port of that name; positional arguments come first
                   and fill ports in declaration order
              | '(' expr ')'
              | 'if' expr '{' expr '}' 'else' '{' expr '}'
              | 'collect' IDENT 'in' 'range' '(' expr ')' '{' block_body '}'
              | 'fold' IDENT 'in' 'range' '(' expr ')' 'from' expr
                'as' IDENT ('checkpoint' NUMBER)? '{' block_body '}'
                -- state transition fold (v0.11): body maps the
                   accumulator `state` (and step index) to the next
                   state; optional checkpoint interval (in steps)
                   enables the runtime state cache
              | '{' block_body '}'
              | '[' (expr (',' expr)* ','?)? ']'
                -- array literal (v0.27); [] is a checker error (no
                   element type to infer -- use array_empty_f32())
              | STRING   (a shape literal: type 'shape', v0.51,
                          e.g. instances_one("leg", m), let s = "leg";
                          with '/' it is a path literal: type 'path',
                          v0.52, e.g. let p = "room/chair1". A
                          one-segment literal is a shape unless the
                          context expects a path)
  postfix    := primary ('.' IDENT | '[' expr ']')*
                -- field/port access and array indexing a[i]
  block_body := ('let' ... ';')* expr
"""
import re

from .lexer import CompileError, KEYWORDS
from . import ast_nodes as A

TYPES = {"f32", "i32", "bool", "vec3", "mat4", "frame", "quat", "instances",
         "splats", "geometry", "field", "shape", "path",
         "prototypes"}
ARRAY_ELEM_TYPES = {"f32", "i32", "vec3", "mat4", "quat"}


class Parser:
    def __init__(self, toks):
        self.toks = toks
        self.i = 0

    def peek(self):
        return self.toks[self.i]

    def next(self):
        t = self.toks[self.i]
        self.i += 1
        return t

    def error(self, msg, tok=None):
        t = tok or self.peek()
        raise CompileError(msg, t.line, t.col)

    def expect_sym(self, sym):
        t = self.next()
        if t.kind != "sym" or t.text != sym:
            self.error(f"expected '{sym}', got '{t.text or 'end of file'}'", t)
        return t

    def accept_sym(self, sym):
        t = self.peek()
        if t.kind == "sym" and t.text == sym:
            self.i += 1
            return True
        return False

    def expect_keyword(self, kw):
        t = self.next()
        if t.kind != "ident" or t.text != kw:
            self.error(f"expected '{kw}', got '{t.text or 'end of file'}'", t)
        return t

    def expect_word(self, word):
        # Contextual keyword (from / as / checkpoint): not reserved
        # globally, so existing code may still use them as names.
        t = self.next()
        if t.kind != "ident" or t.text != word:
            self.error(
                f"expected '{word}' in fold expression, "
                f"got '{t.text or 'end of file'}'", t)
        return t

    def expect_ident(self, what="identifier"):
        t = self.next()
        if t.kind != "ident" or t.text in KEYWORDS:
            self.error(f"expected {what}, got '{t.text or 'end of file'}'", t)
        return t

    # ---- top level ----
    def parse_program(self):
        compounds = []
        imports = []
        while self.peek().kind == "ident" and self.peek().text in (
                "compound", "import"):
            if self.peek().text == "import":
                imports.append(self.parse_import())
            else:
                compounds.append(self.parse_compound())
        scene = None
        scene_params = []
        if self.peek().kind == "ident" and self.peek().text == "scene":
            scene, scene_params = self.parse_scene()
        t = self.peek()
        if t.kind != "eof":
            self.error(
                f"unexpected '{t.text}' "
                + ("after scene block" if scene is not None
                   else "at top level (expected 'import', 'compound' "
                        "or 'scene')"), t)
        return A.Program(compounds, scene, imports, scene_params)

    def parse_import(self):
        kw = self.expect_keyword("import")
        t = self.next()
        if t.kind != "string":
            self.error(
                "expected a path string after 'import', e.g. "
                f'import "lib/parts.scene"; got \'{t.text}\'', t)
        self.expect_sym(";")
        return A.Import(t.text, kw.line, kw.col)

    def parse_type(self):
        tt = self.next()
        if tt.kind != "ident" or tt.text not in TYPES:
            self.error(
                f"expected a type (f32, i32, bool, vec3, mat4, frame, "
                "quat, instances, splats, geometry, field, shape, path, "
                "prototypes, "
                "or f32[] / i32[] / "
                "vec3[] / mat4[] / quat[]), "
                f"got '{tt.text}'", tt)
        ty = tt.text
        if self.peek().kind == "sym" and self.peek().text == "[":
            self.next()
            self.expect_sym("]")
            if ty not in ARRAY_ELEM_TYPES:
                self.error(
                    f"array element type must be f32, i32, vec3, "
                    f"mat4 or quat, "
                    f"got '{ty}[]' (arrays of {ty} are not "
                    "supported yet)", tt)
            ty = ("array", ty)
        return ty

    def parse_ports(self):
        ports = []
        if self.peek().kind == "sym" and self.peek().text == ")":
            return ports
        while True:
            name = self.expect_ident("port name")
            self.expect_sym(":")
            ty = self.parse_type()
            ports.append(A.Port(name.text, ty, name.line, name.col))
            if not self.accept_sym(","):
                break
        return ports

    def parse_compound(self):
        kw = self.expect_keyword("compound")
        name = self.expect_ident("compound name")
        self.expect_sym("(")
        inputs = self.parse_ports()
        self.expect_sym(")")
        self.expect_sym("->")
        self.expect_sym("(")
        outputs = self.parse_ports()
        self.expect_sym(")")
        self.expect_sym("{")
        body = []
        while not (self.peek().kind == "sym" and self.peek().text == "}"):
            body.append(self.parse_compound_stmt())
        self.expect_sym("}")
        return A.Compound(name.text, inputs, outputs, body, kw.line, kw.col)

    def parse_compound_stmt(self):
        t = self.peek()
        if t.kind == "ident" and t.text == "let":
            return self.parse_let()
        if t.kind == "ident" and t.text == "require":
            # Contextual keyword (like note / fold's from): 'require'
            # stays usable as a variable or compound name elsewhere.
            kw = self.next()
            label = None
            if self.peek().kind == "string":
                label = self.next().text
            expr = self.parse_expr()
            self.expect_sym(";")
            return A.Require(kw.line, kw.col, None, expr, label)
        if t.kind == "ident" and t.text == "return":
            return self.parse_return()
        if t.kind == "ident" and t.text == "note":
            self.error(
                "'note' is a scene statement, not a compound "
                "statement: annotations record scene-level intent "
                "(compounds stay pure value functions); put the note "
                "in the scene, targeting a provenance path if it "
                "concerns one part", t)
        self.error(
            f"expected 'let', 'require' or 'return' in compound body, "
            f"got '{t.text}'", t)

    def parse_let(self):
        kw = self.expect_keyword("let")
        destructure = self.accept_sym("(")
        names = [self.expect_ident("variable name").text]
        annotation = None
        if destructure:
            while self.accept_sym(","):
                names.append(self.expect_ident("variable name").text)
            self.expect_sym(")")
        elif self.accept_sym(":"):
            # Type annotation (v1.33): `let cols: i32 = 9;`
            annotation = self.parse_type()
        self.expect_sym("=")
        expr = self.parse_expr()
        self.expect_sym(";")
        return A.Let(kw.line, kw.col, None, names, expr, destructure,
                     annotation)

    def parse_return(self):
        kw = self.expect_keyword("return")
        # Tuple form: '(' ret ',' ... ')' ';' where ret is an expr or
        # a named `port: expr` (v0.25). Distinguish from a
        # parenthesized expr by lookahead: a comma at depth 1 before
        # the matching ')', or a leading `IDENT ':'` (named return,
        # which also allows the single-port form `return (p: v);`).
        if self.peek().kind == "sym" and self.peek().text == "(":
            depth = 0
            bracket = 0
            j = self.i
            is_tuple = False
            while j < len(self.toks):
                tk = self.toks[j]
                if tk.kind == "sym" and tk.text == "(":
                    depth += 1
                elif tk.kind == "sym" and tk.text == ")":
                    depth -= 1
                    if depth == 0:
                        break
                elif tk.kind == "sym" and tk.text == "[":
                    bracket += 1
                elif tk.kind == "sym" and tk.text == "]":
                    bracket -= 1
                elif (tk.kind == "sym" and tk.text == ","
                        and depth == 1 and bracket == 0):
                    is_tuple = True
                    break
                j += 1
            if not is_tuple:
                t1 = self.toks[self.i + 1] if self.i + 1 < len(self.toks) else None
                t2 = self.toks[self.i + 2] if self.i + 2 < len(self.toks) else None
                if (t1 is not None and t1.kind == "ident"
                        and t1.text not in KEYWORDS
                        and t2 is not None and t2.kind == "sym"
                        and t2.text == ":"):
                    is_tuple = True
            if is_tuple:
                self.expect_sym("(")
                exprs, names = self.parse_return_values()
                self.expect_sym(")")
                self.expect_sym(";")
                return A.Return(kw.line, kw.col, None, exprs, names)
        expr = self.parse_expr()
        self.expect_sym(";")
        return A.Return(kw.line, kw.col, None, [expr], [None])

    def parse_return_values(self):
        """Return values inside the tuple parens: positional exprs,
        then named `port: expr` (v0.25), mirroring parse_args. A
        positional value after a named one is an error: positional
        values fill output ports in declaration order, so allowing
        them after named ones would make the binding depend on
        counting. Returns (exprs, names) with names parallel to
        exprs (None, or (port_name, line, col))."""
        exprs = []
        names = []
        seen_named = False
        while True:
            t = self.peek()
            nxt = self.toks[self.i + 1] if self.i + 1 < len(self.toks) else t
            if (t.kind == "ident" and t.text not in KEYWORDS
                    and nxt.kind == "sym" and nxt.text == ":"):
                self.next()
                self.next()
                seen_named = True
                names.append((t.text, t.line, t.col))
                exprs.append(self.parse_expr())
            else:
                if seen_named:
                    self.error(
                        "positional return value after a named return "
                        "value; once a value is named (port: value), "
                        "the rest must be named too", t)
                names.append(None)
                exprs.append(self.parse_expr())
            if not self.accept_sym(","):
                break
        return exprs, names

    # ---- scene parameters (v0.64) ----
    # scene(t: f32, seat_w: f32 = 0.45 in [0.25, 0.8], steps: i32 = 12)
    # The first parameter may be the evaluation time (f32, no
    # default, as before v0.64); every other parameter is a typed
    # host input with a mandatory literal default. Defaults are
    # literals only -- a scene parameter declaration is metadata a
    # host reads (name / type / default / range), not an expression
    # to evaluate.
    def _signed_number(self, what):
        sign = 1.0
        if self.accept_sym("-"):
            sign = -1.0
        t = self.next()
        if t.kind != "number":
            self.error(f"expected a number literal for {what}, "
                       f"got '{t.text or 'end of file'}'", t)
        is_int = not any(c in t.text for c in ".eE")
        return sign * float(t.text), is_int, t

    def _scene_param_default(self, name_tok, ty):
        if ty == "bool":
            t = self.next()
            if t.kind != "ident" or t.text not in ("true", "false"):
                self.error(
                    f"scene parameter '{name_tok.text}' is bool; its "
                    f"default must be true or false, got '{t.text}'", t)
            return (1.0 if t.text == "true" else 0.0,)
        if ty == "vec3":
            t = self.next()
            if t.kind != "ident" or t.text != "vec3":
                self.error(
                    f"scene parameter '{name_tok.text}' is vec3; its "
                    "default must be a vec3 literal, e.g. "
                    f"vec3(0.8, 0.2, 0.2), got '{t.text}'", t)
            self.expect_sym("(")
            comps = [self._signed_number("vec3 default")[0]]
            while self.accept_sym(","):
                comps.append(self._signed_number("vec3 default")[0])
            self.expect_sym(")")
            if len(comps) == 1:
                comps = comps * 3
            if len(comps) != 3:
                self.error(
                    f"vec3 default for scene parameter "
                    f"'{name_tok.text}' takes 1 or 3 components, "
                    f"got {len(comps)}", t)
            return tuple(comps)
        value, is_int, t = self._signed_number(
            f"scene parameter '{name_tok.text}' default")
        if ty == "i32":
            if not is_int:
                self.error(
                    f"scene parameter '{name_tok.text}' is i32; its "
                    f"default must be an integer literal, got "
                    f"'{t.text}'", t)
            if not (-2**31 <= value <= 2**31 - 1):
                self.error(
                    f"scene parameter '{name_tok.text}' default "
                    f"{value:g} is outside the i32 range", t)
        return (value,)

    def parse_scene_params(self):
        params = []
        seen = set()
        if self.peek().kind == "sym" and self.peek().text == ")":
            return params
        while True:
            name = self.expect_ident("scene parameter name")
            if name.text in seen:
                self.error(
                    f"duplicate scene parameter '{name.text}'", name)
            seen.add(name.text)
            self.expect_sym(":")
            tt = self.next()
            if tt.kind != "ident" or tt.text not in (
                    "f32", "i32", "bool", "vec3"):
                self.error(
                    f"scene parameter '{name.text}' must be f32, i32, "
                    f"bool or vec3 (host-supplied scalars/vectors; "
                    f"mat4/instances/geometry/etc. are built inside "
                    f"the scene), got '{tt.text}'", tt)
            ty = tt.text
            default = None
            rng = None
            is_time = False
            if self.accept_sym("="):
                default = self._scene_param_default(name, ty)
                if (self.peek().kind == "ident"
                        and self.peek().text == "in"):
                    self.next()
                    if ty not in ("f32", "i32"):
                        self.error(
                            f"scene parameter '{name.text}' is {ty}; "
                            "a range 'in [lo, hi]' is only for f32/i32 "
                            "parameters", name)
                    self.expect_sym("[")
                    lo, lo_int, lo_tok = self._signed_number("range low")
                    self.expect_sym(",")
                    hi, hi_int, hi_tok = self._signed_number("range high")
                    self.expect_sym("]")
                    if ty == "i32" and not (lo_int and hi_int):
                        self.error(
                            f"scene parameter '{name.text}' is i32; "
                            "its range bounds must be integer "
                            "literals", lo_tok)
                    if lo > hi:
                        self.error(
                            f"scene parameter '{name.text}' range "
                            f"[{lo:g}, {hi:g}] is empty (lo > hi)",
                            lo_tok)
                    if not (lo <= default[0] <= hi):
                        self.error(
                            f"scene parameter '{name.text}' default "
                            f"{default[0]:g} is outside its range "
                            f"[{lo:g}, {hi:g}]", name)
                    rng = (lo, hi)
            elif not params and ty == "f32":
                # Legacy form: the first parameter with no default
                # is the evaluation time.
                is_time = True
            else:
                self.error(
                    f"scene parameter '{name.text}' needs a literal "
                    f"default, e.g. {name.text}: {ty} = "
                    + {"f32": "0.45", "i32": "12", "bool": "true",
                       "vec3": "vec3(0.8, 0.2, 0.2)"}[ty]
                    + " (only the first parameter may omit it, as "
                    "the evaluation time scene(t: f32, ...))", name)
            params.append(A.Port(name.text, ty, name.line, name.col,
                                 default, rng, is_time))
            if not self.accept_sym(","):
                break
        return params

    def parse_scene(self):
        kw = self.expect_keyword("scene")
        params = []
        if self.accept_sym("("):
            params = self.parse_scene_params()
            self.expect_sym(")")
        self.expect_sym("{")
        stmts = self.parse_scene_stmts()
        self.expect_sym("}")
        return stmts, params

    def parse_scene_stmts(self):
        stmts = []
        while not (self.peek().kind == "sym" and self.peek().text == "}"):
            stmts.append(self.parse_scene_stmt())
        return stmts

    def parse_scene_stmt(self):
        t = self.peek()
        if t.kind == "ident":
            if t.text == "let":
                return self.parse_let()
            if t.text == "instance":
                kw = self.next()
                name = None
                if self.peek().kind == "string":
                    name = self.next().text
                expr = self.parse_expr()
                self.expect_sym(";")
                return A.Instance(kw.line, kw.col, None, name, expr)
            if t.text == "instanced":
                # Contextual keyword (like note): 'instanced' stays
                # usable as a variable name elsewhere.
                # instanced <instances expr> with <prototypes expr>;
                # emits the part set plus its binding table as one
                # shared-representation block (v0.98), the exit-side
                # counterpart of instances_to_geometry(parts, table).
                kw = self.next()
                expr = self.parse_expr()
                w = self.peek()
                if w.kind != "ident" or w.text != "with":
                    self.error(
                        "instanced statement takes a prototypes "
                        "table: 'instanced <parts> with <table>;' "
                        f"(got '{w.text}')", w)
                self.next()
                table = self.parse_expr()
                self.expect_sym(";")
                return A.Instance(kw.line, kw.col, None, None, expr,
                                  kind="instanced", table=table)
            if t.text == "splats":
                kw = self.next()
                expr = self.parse_expr()
                self.expect_sym(";")
                return A.Instance(kw.line, kw.col, None, None, expr,
                                  kind="splats")
            if t.text == "geometry":
                kw = self.next()
                name = None
                if self.peek().kind == "string":
                    name = self.next().text
                expr = self.parse_expr()
                self.expect_sym(";")
                return A.Instance(kw.line, kw.col, None, name, expr,
                                  kind="geometry")
            if t.text == "output":
                kw = self.next()
                label = None
                # output "name" expr; (v1.25): a leading string
                # followed by more than ';' is the value's name;
                # a lone string stays a shape/path value output.
                if (self.peek().kind == "string"
                        and self.toks[self.i + 1].text != ";"):
                    tok = self.next()
                    label = tok.text
                    if (not re.fullmatch(
                            r"[A-Za-z_][A-Za-z0-9_.-]*", label)
                            or label in ("f32", "i32", "bool",
                                         "vec3", "mat4", "frame",
                                         "quat", "shape", "path")):
                        self.error(
                            "output name must be an identifier-like "
                            f"token (got {label!r}); it is printed "
                            "unquoted as 'output <name> <kind> ...'",
                            tok)
                expr = self.parse_expr()
                self.expect_sym(";")
                return A.Output(kw.line, kw.col, None, expr, label)
            if t.text == "assert":
                kw = self.next()
                label = None
                if self.peek().kind == "string":
                    label = self.next().text
                expr = self.parse_expr()
                self.expect_sym(";")
                return A.Assert(kw.line, kw.col, None, expr, label)
            if t.text == "note":
                # Contextual keyword (like fold's from/as): 'note'
                # stays usable as a variable name elsewhere.
                # note "key" "text";            scene-level
                # note "target/path" "key" "text";  targeted (v0.39)
                kw = self.next()
                strs = []
                while self.peek().kind == "string":
                    strs.append(self.next().text)
                if len(strs) not in (2, 3):
                    self.error(
                        "note takes two or three string literals: "
                        'note "key" "text"; or '
                        'note "target/path" "key" "text"; '
                        f"got {len(strs)}", kw)
                self.expect_sym(";")
                if len(strs) == 2:
                    return A.Note(kw.line, kw.col, None,
                                  None, strs[0], strs[1])
                return A.Note(kw.line, kw.col, None,
                              strs[0], strs[1], strs[2])
            if t.text == "require":
                self.error(
                    "'require' is a compound statement (a "
                    "precondition on the compound's inputs), not a "
                    "scene statement; use 'assert' to verify scene "
                    "results", t)
            if t.text == "for":
                kw = self.next()
                var = self.expect_ident("loop variable")
                self.expect_keyword("in")
                self.expect_keyword("range")
                self.expect_sym("(")
                count = self.parse_expr()
                self.expect_sym(")")
                self.expect_sym("{")
                body = self.parse_scene_stmts()
                self.expect_sym("}")
                return A.For(kw.line, kw.col, None, var.text, count, body)
        self.error(
            "expected 'let', 'instance', 'instanced', 'splats', "
            "'geometry', 'output', "
            "'assert', 'note' or 'for' "
            f"in scene block, got '{t.text}'", t)

    # ---- expressions ----
    def parse_expr(self):
        return self.parse_or()

    def _binary_level(self, sub, ops):
        lhs = sub()
        while self.peek().kind == "sym" and self.peek().text in ops:
            op = self.next()
            rhs = sub()
            lhs = A.Binary(op.line, op.col, None, op.text, lhs, rhs)
        return lhs

    def parse_or(self):
        return self._binary_level(self.parse_and, {"||"})

    def parse_and(self):
        return self._binary_level(self.parse_eq, {"&&"})

    def parse_eq(self):
        return self._binary_level(self.parse_cmp, {"==", "!="})

    def parse_cmp(self):
        return self._binary_level(self.parse_add, {"<", "<=", ">", ">="})

    def parse_add(self):
        return self._binary_level(self.parse_mul, {"+", "-"})

    def parse_mul(self):
        return self._binary_level(self.parse_unary, {"*", "/", "%"})

    def parse_unary(self):
        t = self.peek()
        if t.kind == "sym" and t.text in ("-", "!"):
            self.next()
            expr = self.parse_unary()
            return A.Unary(t.line, t.col, None, t.text, expr)
        return self.parse_postfix()

    def parse_postfix(self):
        expr = self.parse_primary()
        while self.peek().kind == "sym" and self.peek().text in (".", "["):
            if self.peek().text == "[":
                bracket = self.next()
                index = self.parse_expr()
                self.expect_sym("]")
                expr = A.Index(bracket.line, bracket.col, None, expr, index)
                continue
            dot = self.next()
            name = self.next()
            if name.kind != "ident":
                self.error(f"expected field name after '.', got '{name.text}'", name)
            expr = A.Field(dot.line, dot.col, None, expr, name.text)
        return expr

    def parse_primary(self):
        t = self.next()
        if t.kind == "number":
            # Integer-form literal (no '.'/exponent): contextually
            # typed i32/f32 by the checker (v0.34).
            int_value = int(t.text) if t.text.isdigit() else None
            return A.Num(t.line, t.col, None, float(t.text), int_value)
        if t.kind == "string":
            return A.Str(t.line, t.col, None, t.text)
        if t.kind == "ident":
            if t.text == "true":
                return A.Bool(t.line, t.col, None, True)
            if t.text == "false":
                return A.Bool(t.line, t.col, None, False)
            if t.text == "if":
                cond = self.parse_expr()
                self.expect_sym("{")
                then = self.parse_expr()
                self.expect_sym("}")
                self.expect_keyword("else")
                self.expect_sym("{")
                els = self.parse_expr()
                self.expect_sym("}")
                return A.If(t.line, t.col, None, cond, then, els)
            if t.text == "collect":
                var = self.expect_ident("loop variable")
                self.expect_keyword("in")
                self.expect_keyword("range")
                self.expect_sym("(")
                count = self.parse_expr()
                self.expect_sym(")")
                self.expect_sym("{")
                body = self.parse_block_body(t)
                self.expect_sym("}")
                return A.Collect(t.line, t.col, None, var.text, count, body)
            if t.text == "fold":
                var = self.expect_ident("loop variable")
                self.expect_keyword("in")
                self.expect_keyword("range")
                self.expect_sym("(")
                count = self.parse_expr()
                self.expect_sym(")")
                self.expect_word("from")
                initial = self.parse_expr()
                self.expect_word("as")
                state_var = self.expect_ident("state variable")
                checkpoint = None
                if (self.peek().kind == "ident"
                        and self.peek().text == "checkpoint"):
                    self.next()
                    num = self.next()
                    if num.kind != "number":
                        self.error(
                            "expected a step interval number after "
                            f"'checkpoint', got '{num.text}'", num)
                    checkpoint = float(num.text)
                self.expect_sym("{")
                body = self.parse_block_body(t)
                self.expect_sym("}")
                return A.Fold(t.line, t.col, None, var.text, count,
                              initial, state_var.text, checkpoint, body)
            if t.text in KEYWORDS:
                self.error(f"unexpected keyword '{t.text}' in expression", t)
            if self.peek().kind == "sym" and self.peek().text == "(":
                self.next()
                args, arg_names = self.parse_args(t)
                self.expect_sym(")")
                return A.Call(t.line, t.col, None, t.text, args, arg_names)
            return A.Var(t.line, t.col, None, t.text)
        if t.kind == "sym" and t.text == "(":
            expr = self.parse_expr()
            self.expect_sym(")")
            return expr
        if t.kind == "sym" and t.text == "{":
            body = self.parse_block_body(t)
            self.expect_sym("}")
            return body
        if t.kind == "sym" and t.text == "[":
            elems = []
            if not (self.peek().kind == "sym" and self.peek().text == "]"):
                while True:
                    elems.append(self.parse_expr())
                    if not self.accept_sym(","):
                        break
                    if self.peek().kind == "sym" and self.peek().text == "]":
                        break  # trailing comma
            self.expect_sym("]")
            return A.ArrayLit(t.line, t.col, None, elems)
        self.error(f"expected an expression, got '{t.text or 'end of file'}'", t)

    def parse_args(self, callee_tok):
        """Call arguments: positional exprs, then named `port: expr`
        (v0.18). A positional argument after a named one is an error:
        positional arguments fill input ports in declaration order, so
        allowing them after named ones would make the binding depend
        on counting. Returns (args, arg_names) with arg_names parallel
        to args (None, or (port_name, line, col))."""
        args = []
        arg_names = []
        seen_named = False
        if self.peek().kind == "sym" and self.peek().text == ")":
            return args, arg_names
        while True:
            t = self.peek()
            nxt = self.toks[self.i + 1] if self.i + 1 < len(self.toks) else t
            if (t.kind == "ident" and t.text not in KEYWORDS
                    and nxt.kind == "sym" and nxt.text == ":"):
                self.next()
                self.next()
                seen_named = True
                arg_names.append((t.text, t.line, t.col))
                args.append(self.parse_expr())
            else:
                if seen_named:
                    self.error(
                        "positional argument after a named argument in "
                        f"call to '{callee_tok.text}'; once an argument "
                        "is named (port: value), the rest must be named "
                        "too", t)
                arg_names.append(None)
                args.append(self.parse_expr())
            if not self.accept_sym(","):
                break
        return args, arg_names

    def parse_block_body(self, open_tok):
        """let* expr -- returns expr, or A.Block if there were lets."""
        stmts = []
        while self.peek().kind == "ident" and self.peek().text == "let":
            stmts.append(self.parse_let())
        expr = self.parse_expr()
        if not stmts:
            return expr
        return A.Block(open_tok.line, open_tok.col, None, stmts, expr)
