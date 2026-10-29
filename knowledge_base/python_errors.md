# Python failures

## ModuleNotFoundError and dependency installation
Evidence: `ModuleNotFoundError: No module named 'requests'` indicates the active environment cannot import requests. It does not prove which requirements file or environment is wrong. Check interpreter, virtual environment, installed packages and dependency lock. If the app imports a missing dependency, add a reviewed compatible pinned distribution to requirements.txt, rebuild the isolated image and rerun tests. Python module names and distribution names can differ. Do not invent a version without compatibility evidence.

## SyntaxError
The parser cannot compile a source file. Read the file/line in the traceback and inspect surrounding indentation, parentheses and quotes. AST parsing can identify syntax errors without executing the source. Regenerate a reviewed patch and run tests in isolation.

## Package version conflict
Inspect pip resolution errors and Python support ranges. Recreate a clean environment using pinned dependencies. Do not blindly upgrade all packages; verify compatible constraints in a review branch.
