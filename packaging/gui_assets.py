"""Rebuild src/datasheets_md/gui/assets/: the desktop app's fonts and icon font, subset small.

Not run at install time: the subset files are committed. Rerun after adding an icon to ICONS.

    pip install fonttools ttfautohint-py
    python packaging/gui_assets.py <sources>

<sources> holds the upstream files (all SIL OFL 1.1, the icons Pictogrammers Free License):
    Inter-Regular.ttf, Inter-Medium.ttf, Inter-SemiBold.ttf      github.com/rsms/inter v4.1, extras/ttf/
    SpaceGrotesk[wght].ttf                                       github.com/floriankarsten/space-grotesk, fonts/ttf/
    JetBrainsMono-Regular.ttf, JetBrainsMono-Medium.ttf          github.com/JetBrains/JetBrainsMono v2.304
    materialdesignicons-webfont.ttf, materialdesignicons.css     npm @mdi/font 7.4.47
"""
import json
import re
import sys
from pathlib import Path

from fontTools import subset
from fontTools.ttLib import TTFont
from fontTools.varLib import instancer
from ttfautohint import ttfautohint

OUT = Path(__file__).parents[1] / "src" / "datasheets_md" / "gui" / "assets"
# Latin, Latin-1 and the punctuation, arrows and symbols a datasheet or a path shows.
TEXT = "U+0020-007E,U+00A0-00FF,U+0131,U+0152-0153,U+2010-2027,U+2030-203A,U+2190-2195,U+2212,U+2022,U+00D7,U+2026"
ICONS = ["database-outline", "chip", "chevron-down", "arrow-down-circle-outline", "arrow-up-circle-outline",
         "magnify", "refresh", "circle-medium", "plus", "minus", "file-pdf-box", "pencil-outline", "folder-outline",
         "folder-open-outline", "download-outline", "open-in-new", "lightbulb-on-outline", "account-group-outline",
         "check", "cloud-outline", "file-document-outline", "swap-vertical", "server-outline", "arrow-up",
         "arrow-down", "alert-outline", "close", "account-circle-outline", "cog-outline", "history",
         "alert-circle-outline", "information-outline"]


def _subset(font, unicodes, out):
    options = subset.Options()
    options.layout_features = ["*"]
    options.name_IDs = ["*"]
    options.notdef_outline = True
    sub = subset.Subsetter(options)
    sub.populate(unicodes=subset.parse_unicodes(unicodes) if isinstance(unicodes, str) else unicodes)
    sub.subset(font)
    font.save(out)
    print(f"{out.name}: {out.stat().st_size // 1024} KB")


def main(src):
    src = Path(src)
    OUT.mkdir(parents=True, exist_ok=True)
    for name in ("Inter-Regular", "Inter-Medium", "Inter-SemiBold", "JetBrainsMono-Regular", "JetBrainsMono-Medium"):
        _subset(TTFont(src / f"{name}.ttf"), TEXT, OUT / f"{name}.ttf")
    for weight, style in ((500, "Medium"), (600, "SemiBold"), (700, "Bold")):
        font = instancer.instantiateVariableFont(TTFont(src / "SpaceGrotesk[wght].ttf"), {"wght": weight})
        font["OS/2"].usWeightClass = weight     # what Qt matches a weight on
        for record_id, text in ((1, f"Space Grotesk {style}"), (2, "Regular"), (4, f"Space Grotesk {style}"),
                                (6, f"SpaceGrotesk-{style}"), (16, "Space Grotesk"), (17, style)):
            font["name"].setName(text, record_id, 3, 1, 0x409)
        out = OUT / f"SpaceGrotesk-{style}.ttf"
        _subset(font, TEXT, out)
        # The variable font carries no hinting, so its instances draw ragged edges at 12 px on
        # Windows; ttfautohint gives them what Inter and JetBrains Mono ship with.
        out.write_bytes(ttfautohint(in_buffer=out.read_bytes()))
        print(f"{out.name}: hinted, {out.stat().st_size // 1024} KB")
    css = (src / "materialdesignicons.css").read_text()
    codes = {}
    for icon in ICONS:
        found = re.search(rf'\.mdi-{re.escape(icon)}::before \{{\s*content: "\\([0-9A-Fa-f]+)"', css)
        if not found:
            sys.exit(f"no icon {icon} in materialdesignicons.css")
        codes[icon] = int(found.group(1), 16)
    _subset(TTFont(src / "materialdesignicons-webfont.ttf"), sorted(codes.values()), OUT / "icons.ttf")
    (OUT / "icons.json").write_text(json.dumps(codes, indent=1, sort_keys=True) + "\n")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else ".")
