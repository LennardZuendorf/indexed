"""Static import routing shared by the parser and the inventory resolver."""

# Keep the existing chunk boundaries for files using a grammar just for imports.
GRAMMAR_ALIASES = {
    ".mjs": ".js",
    ".cjs": ".js",
    ".mts": ".ts",
    ".cts": ".ts",
    ".cc": ".cpp",
    ".cxx": ".cpp",
    ".hpp": ".cpp",
    ".hh": ".cpp",
    ".hxx": ".cpp",
    ".ipp": ".cpp",
    ".cu": ".cpp",
    ".cuh": ".cpp",
}
SCRIPT = frozenset(".rb .php .lua .r .sh .bash .zsh .ps1 .pl .pm .jl".split())
TYPED = frozenset(
    ".cs .csx .fs .fsx .vb .kt .kts .swift .scala .sc .dart .groovy".split()
)
EXTRA = frozenset(
    ".vue .svelte .astro .css .scss .sass .less .proto .sql .graphql .gql .zig .ex .exs .erl .hrl .hs".split()
)
OTHER = frozenset(".m .mm .f .for .f90 .f95 .f03 .f08 .sol .gd".split())
TEXT_IMPORTS = SCRIPT | TYPED | EXTRA | OTHER
