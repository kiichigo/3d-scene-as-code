"""Module loader: resolves `import "relative/path.scene";` (v0.6).

Design:
- Import paths are relative to the importing file's directory. There is
  no search path and no package registry -- what a scene depends on is
  visible from the text and the file tree (explicitness over magic).
- An imported (library) file may define compounds and import further
  files, but must not contain a scene block. Only the root file has a
  scene, and it must have exactly one.
- Imports form a DAG: a cycle is a compile error naming the chain.
  Diamond imports (the same file reached twice) are loaded once.
- All compounds share one flat namespace (no per-module qualification
  yet). A name defined in two different files is a compile error
  naming both files, rather than silently shadowing.
- The merged program is what the checker/codegen see, so whole-graph
  optimization and boundary erasure work across files unchanged.
"""
import os

from .lexer import tokenize, CompileError
from .parser import Parser
from . import ast_nodes as A


def _display(path):
    """Path as shown in error messages: relative to cwd when possible."""
    try:
        rel = os.path.relpath(path)
    except ValueError:
        return path
    return rel if not rel.startswith(".." + os.sep) else path


class _Loader:
    def __init__(self):
        self.sources = {}    # canonical path -> source text
        self.compounds = []  # merged, in load order
        self.defined_in = {}  # compound name -> display path
        self.loaded = set()  # canonical paths fully processed

    def load_root(self, src, base_dir, display_name):
        program = self._parse(src, display_name)
        if program.scene is None:
            raise CompileError(
                "no scene block: the root file must contain exactly one "
                "scene { ... } (library files without a scene can only "
                "be imported)", file=display_name)
        self.sources[os.path.realpath(
            os.path.join(base_dir, display_name))] = src
        self._merge_compounds(program, display_name)
        for imp in program.imports:
            self._load_import(imp, base_dir, display_name, stack=[])
        program.compounds = self.compounds
        program.scene_file = display_name
        return program

    def _parse(self, src, display_name):
        try:
            return Parser(tokenize(src)).parse_program()
        except CompileError as e:
            if e.file is None:
                e.file = display_name
                e.args = (f"{display_name}:{e.line}:{e.col}: {e.msg}",)
            raise

    def _merge_compounds(self, program, display_name):
        for c in program.compounds:
            if c.name in self.defined_in:
                raise CompileError(
                    f"duplicate compound '{c.name}': already defined in "
                    f"{self.defined_in[c.name]} (all compounds share one "
                    "namespace; rename one of them)",
                    c.line, c.col, file=display_name)
            self.defined_in[c.name] = display_name
            c.source_file = display_name
            self.compounds.append(c)

    def _load_import(self, imp, base_dir, importer_display, stack):
        path = os.path.realpath(os.path.join(base_dir, imp.path))
        display = _display(path)
        if path in stack:
            chain = " -> ".join(
                _display(p) for p in stack[stack.index(path):] + [path])
            raise CompileError(
                f"import cycle: {chain} (imports must form a DAG)",
                imp.line, imp.col, file=importer_display)
        if path in self.loaded:
            return  # diamond import: already merged
        if not os.path.isfile(path):
            raise CompileError(
                f"imported file not found: {imp.path!r} "
                f"(resolved to {display}, relative to "
                f"{os.path.dirname(importer_display) or '.'})",
                imp.line, imp.col, file=importer_display)
        with open(path) as f:
            src = f.read()
        self.sources[path] = src
        program = self._parse(src, display)
        if program.scene is not None:
            raise CompileError(
                f"imported file {imp.path!r} contains a scene block; "
                "library files may only define compounds and imports",
                imp.line, imp.col, file=importer_display)
        self._merge_compounds(program, display)
        stack.append(path)
        for sub in program.imports:
            self._load_import(sub, os.path.dirname(path), display, stack)
        stack.pop()
        self.loaded.add(path)


def load_source(src, base_dir, display_name):
    """Load a root scene from source text.

    Returns (program, sources) where sources maps canonical paths of
    every file read (root + imports) to their text, for build-cache
    keying. Imports resolve relative to base_dir.
    """
    loader = _Loader()
    program = loader.load_root(src, base_dir, display_name)
    return program, loader.sources


def load_file(path):
    with open(path) as f:
        src = f.read()
    return load_source(src, os.path.dirname(os.path.abspath(path)), path)
