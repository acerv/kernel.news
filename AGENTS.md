# Rules for AI agents

## Code

- Code must not have external dependencies: use only the standard libraries.
- Code must be human-readable and simple, with no duplication.

## Commits

- Never add Co-developed tags with agent name.

## Comments

- Comment code only when strictly needed, to explain complex parts to a human
  reader.
- Always document Python functions with a docstring in Sphinx format. The
  opening and closing `"""` go on their own lines. Types go in the signature,
  not in the docstring.

  ```python
  def my_function(name: str) -> str:
      """
      My function doc.

      :param name: what the argument is
      :return: what the function gives back
      """
  ```

## Static checks

- After editing Python code, run these commands from the project root and fix
  everything they report:

  ```sh
  ruff format
  ruff check
  pyright
  ```

- Use the latest versions of `ruff` and `pyright`, as the static analysis
  workflow does: older ones miss some of the errors.
- Fix the code instead of silencing a check. When a check must be silenced,
  do it on that line only and say why.

## Others

- Do not leak infrastructure or server setup inside the project.
