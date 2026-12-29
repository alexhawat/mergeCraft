"""Overlong YAML integers shared by the CLI and editor routes."""

OVERSIZED_INTEGERS = {
    "hex": "0x" + "f" * 5000,
    "octal": "0" + "7" * 5000,
    "binary": "0b" + "1" * 5000,
    "underscores": "1" + "_0" * 2600,
    "sexagesimal": "1" + ":59" * 1700,
    "explicit": "!!int '0x" + "f" * 5000 + "'",
}
