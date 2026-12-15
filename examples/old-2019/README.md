# Orders API, the 2019 way

Flask + hand-written validation + pandas, set up with pyenv, virtualenv, pip,
pip-tools, black, isort, flake8, mypy and tox. Same feature as `../new-2026`.

```bash
pyenv install 3.8.18 && pyenv local 3.8.18
python -m venv .venv && source .venv/bin/activate
pip install pip-tools && pip-sync requirements.txt requirements-dev.txt
pip install -e .
pytest
```
