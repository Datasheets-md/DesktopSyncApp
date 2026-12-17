# Building the standalone Datasheets.md desktop binaries

The binaries wrap the `[gui]` extra with PyInstaller; CI does this in
`.github/workflows/build.yml` (dispatch it, or push a `v*` tag). Locally:

```bash
pip install ".[gui]" pyinstaller
python -m PyInstaller --onefile --windowed --name "Datasheets.md" \
    --collect-data datasheets_md \
    --icon src/datasheets_md/gui/icon.png \
    --clean packaging/desktop_app.py
```

On Windows use `--icon icon.ico`; on macOS build `--onedir` with
`--icon icon-windowed.icns`. `--collect-data` takes the app's fonts, icons and
logo (`src/datasheets_md/gui/assets/`) along.

The version is `__version__` in `src/datasheets_md/__init__.py`.
