# Manager-Diagnostics

Small, auditable diagnostics for an allocator who selects and monitors hedge fund managers. Each
tool answers one question from monthly returns and fee terms, and ships as a method note, a
formula workbook and a Python check. The methods come from published sources, and every example
here uses invented data.

Read [docs/DESIGN.md](docs/DESIGN.md) first. It defines what a tool must ship, the input file
format and what is out of scope.

## Use

```bash
pip install -e ".[dev]"
manager-diagnostics --list
```

`--list` prints the number of installed tools and one line for each. A tool runs as
`manager-diagnostics <tool> [options]`.

## Develop

```bash
pytest
ruff check src/ tests/
black --check src/ tests/
mypy src/
```

Continuous integration and agent automation come from
[stranske/Workflows](https://github.com/stranske/Workflows). See
[WORKFLOW_USER_GUIDE.md](WORKFLOW_USER_GUIDE.md).

## Licence

MIT. See [LICENSE](LICENSE).
