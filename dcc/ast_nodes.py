"""AST nodes. Every node carries source position; checker annotates .ty."""
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class Node:
    line: int = 0
    col: int = 0
    ty: object = field(default=None, compare=False)


# ---- expressions ----
@dataclass
class Num(Node):
    value: float = 0.0
    # Integer-form literal (`4`, no '.'/exponent) (v0.34): its type
    # is contextual -- i32 where an i32 is expected (i32 port,
    # i32 operand, index, range count), f32 elsewhere, so existing
    # code that writes `4` for an f32 keeps working. int_value is
    # the exact integer (Python int, range-checked by the checker
    # when the literal is typed i32); None for float-form literals.
    int_value: object = None


@dataclass
class Bool(Node):
    value: bool = False


@dataclass
class Str(Node):
    # String literal in expression position: a shape literal
    # (v0.51, one segment, type 'shape') or a path literal
    # (v0.52, segments joined by '/', type 'path'). The checker
    # validates it against the provenance-path grammar; the value
    # is the interned name, passable through let bindings and
    # compound ports and comparable with == / !=, but there are
    # no string operations and no other way to build one. A
    # one-segment literal is a shape unless the context expects
    # a path (a path port / path builtin argument). Statement-
    # level strings (assert labels, note key/target/text, import
    # paths, instance/geometry names) are parsed separately and
    # are not Str nodes.
    value: str = ""


@dataclass
class Var(Node):
    name: str = ""


@dataclass
class Call(Node):
    name: str = ""
    args: list = field(default_factory=list)
    # Parallel to args: None for a positional argument, or
    # (port_name, line, col) for a named argument `port: expr`
    # (v0.18). The checker resolves named arguments against the
    # compound's input ports and reorders args into port order, so
    # codegen only ever sees positional order.
    arg_names: list = field(default_factory=list)


@dataclass
class Field(Node):
    obj: object = None
    name: str = ""


@dataclass
class Unary(Node):
    op: str = ""
    expr: object = None


@dataclass
class Binary(Node):
    op: str = ""
    lhs: object = None
    rhs: object = None


@dataclass
class If(Node):
    cond: object = None
    then: object = None
    els: object = None


@dataclass
class Collect(Node):
    # collect i in range(n) { expr } -- merge instances (or splats, v0.10)
    # over iterations. Pure expression form of a loop, so compounds can
    # build part sets procedurally without mutation or side effects.
    var: str = ""
    count: object = None
    body: object = None  # expression; instances or splats
    var_ty: str = "f32"  # loop variable type, set by checker (v0.34)


@dataclass
class Fold(Node):
    # fold i in range(n) from initial as state checkpoint 240 { next }
    # Pure state transition S(i+1) = body(S(i), i): the accumulator is
    # an ordinary value (often a compound-output struct bundling the
    # state ports), never a mutable variable. `checkpoint` is an
    # optional positive step interval at which the runtime caches the
    # state, so evaluating a later time need not restart from step 0.
    var: str = ""
    count: object = None
    initial: object = None
    state_var: str = ""
    checkpoint: object = None  # int step interval, or None
    body: object = None
    var_ty: str = "f32"  # step variable type, set by checker (v0.34)
    captured: list = field(default_factory=list)  # [(name, ty)] for cache key


@dataclass
class Block(Node):
    # { let x = ...; expr } -- scoped let bindings + final expression.
    stmts: list = field(default_factory=list)  # list[Let]
    expr: object = None


@dataclass
class ArrayLit(Node):
    # [expr, expr, ...] -- array literal (v0.27). All elements must
    # share one element type (f32 / vec3 / mat4 / quat v1.16).
    # The empty literal
    # [] is an error: its element type cannot be inferred, so empty
    # arrays are written array_empty_f32() etc., mirroring
    # instances_empty() / geometry_empty().
    elems: list = field(default_factory=list)


@dataclass
class Index(Node):
    # a[i] -- array indexing (v0.27). An f32 index is rounded to
    # the nearest integer; an i32 index (v0.34) is exact. Either
    # way it must lie in [0, array_len(a)) -- out of range is a
    # runtime error, never a silent clamp.
    obj: object = None
    index: object = None


# ---- statements ----
@dataclass
class Let(Node):
    names: list = field(default_factory=list)  # 1 name, or destructured ports
    expr: object = None
    destructure: bool = False  # True when written as let (a, b) = ...
    # Optional type annotation `let cols: i32 = 9;` (v1.33):
    # a type name or ("array", elem), single-name lets only.
    # The annotation is the expected type for the right-hand
    # side, so integer literals type as i32 in a let the same
    # way they do at an i32 port.
    annotation: object = None


@dataclass
class Return(Node):
    exprs: list = field(default_factory=list)  # one per output port
    # Parallel to exprs: None for a positional value, or
    # (port_name, line, col) for a named return `port: expr`
    # (v0.25). The checker resolves named values against the
    # compound's output ports and reorders exprs into port order,
    # so codegen only ever sees positional order.
    names: list = field(default_factory=list)


@dataclass
class Instance(Node):
    name: Optional[str] = None  # optional instance name (string literal)
    expr: object = None
    # 'instance' emits a mat4 / instances value; 'splats' (v0.10) emits
    # a splats value (Gaussian set); 'geometry' (v0.12) emits a mesh,
    # optionally named; 'instanced' (v0.98) emits an instances value
    # together with a prototypes table (`instanced parts with table;`)
    # so exits can share one prototype geometry per shape kind
    # instead of baking a copy per element. Same node, checker
    # enforces the types.
    kind: str = "instance"
    table: object = None  # prototypes expr, kind == "instanced" only


@dataclass
class Output(Node):
    expr: object = None
    # optional string-literal name: output "penetration" expr;
    # (v1.25) printed as `output penetration f32 <v>` so a host
    # (search / plugin) can read values by name instead of by
    # position. Unnamed output keeps the old line form.
    label: Optional[str] = None


@dataclass
class Assert(Node):
    expr: object = None
    # optional string-literal label: assert "top height" expr;
    # printed instead of the line number (stable under edits)
    label: Optional[str] = None


@dataclass
class Require(Node):
    # require "label" expr;  (v0.43) -- compound precondition: the
    # caller's obligation (steps >= 1, width > 0, opening fits).
    # Silent when it holds (normal output is unchanged no matter
    # how often the compound is called); on failure it prints one
    # `require FAIL ...` line per require site and counts toward
    # the nonzero exit, like a failed assert. Unlike a `valid`
    # output port (soft validity the caller may inspect and
    # recover from), a violated require is a caller bug.
    expr: object = None
    label: Optional[str] = None


@dataclass
class Note(Node):
    # note "key" "text";  /  note "target/path" "key" "text";  (v0.39)
    # Semantic annotation: unverifiable authorial intent (which wall
    # has the windows, which chair is for guests) kept machine-
    # readable, where assert keeps verifiable intent and comments
    # keep human-only intent. All parts are string literals (no
    # string type); target, when present, is a provenance path.
    # Notes never affect evaluation: they emit a note line and are
    # collected into --summary, nothing else.
    target: Optional[str] = None
    key: str = ""
    text: str = ""


@dataclass
class For(Node):
    var: str = ""
    count: object = None  # expression; f32 (var f32) or i32 (var i32, v0.34)
    body: list = field(default_factory=list)
    var_ty: str = "f32"  # loop variable type, set by checker (v0.34)


# ---- declarations ----
@dataclass
class Port:
    name: str
    ty: object  # 'f32'|'i32'|'bool'|'vec3'|'mat4'|'instances'|'splats'|
    # 'geometry'|'field'|'shape'|'path'|('array', elem) with elem
    # f32/i32/vec3/mat4/quat (v1.16)
    line: int = 0
    col: int = 0
    # Scene parameters only (v0.64): a declared scene input beyond
    # the evaluation time. `default` is a tuple of 1-3 floats (bool
    # as 0.0/1.0, vec3 as three components), always present for a
    # scene parameter -- the scene boundary is a host, so the
    # default is what makes the scene evaluable with no host input
    # (compound ports keep the no-defaults rule: their call site is
    # in the text and must determine the value). `range` is an
    # optional (lo, hi) pair for f32/i32 parameters: host metadata
    # (a UI slider range) and a hard validation bound for values
    # the host supplies. `is_time` marks the legacy first parameter
    # `scene(t: f32)` with no default: the evaluation time, driven
    # by --time / --frames, not by --param.
    default: object = None
    range: object = None
    is_time: bool = False


@dataclass
class Import:
    # import "relative/path.scene"; -- path is relative to the importing
    # file's directory. Imported files define compounds (and may import
    # further); they must not contain a scene block.
    path: str
    line: int = 0
    col: int = 0


@dataclass
class Compound:
    name: str
    inputs: list  # list[Port]
    outputs: list  # list[Port]
    body: list  # list of Let, ending with Return
    line: int = 0
    col: int = 0
    source_file: str = ""  # filled in by the loader, for error messages


@dataclass
class Program:
    compounds: list  # list[Compound]
    scene: object  # list of statements, or None in a library file
    imports: list = field(default_factory=list)  # list[Import]
    # Scene parameters (v0.64): [] for a static scene; otherwise a
    # list of Port. The first may be the evaluation time (f32, no
    # default, is_time) -- time is an explicit input to scene
    # evaluation, never a global. The rest are typed host inputs
    # (f32/i32/bool/vec3) with mandatory literal defaults and an
    # optional range, supplied by the host via --param / the
    # dcc_set_param export and described by emitted metadata.
    scene_params: list = field(default_factory=list)
    scene_file: str = ""  # filled in by the loader
    # Hash of all sources + compiler + runtime, filled in by the driver.
    # Part of the simulation checkpoint cache key: editing the program
    # (or the compiler/runtime) invalidates cached states.
    cache_key: str = "dev"
