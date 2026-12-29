"""Where things are, both when run from the repository and as SysLens.exe."""
import sys
from pathlib import Path

FROZEN = getattr(sys, "frozen", False)
if FROZEN:
    HOME = Path(sys.executable).resolve().parent   # folder with SysLens.exe: models/, llama/, data/
    RESOURCES = Path(sys._MEIPASS)                 # files packed into the program
    DATA = HOME / "data"
else:
    HOME = RESOURCES = Path(__file__).resolve().parent.parent
    DATA = HOME / "app" / "data"


def reason(e):
    """Error text in English: Windows words its own errors in the language of the system."""
    text = str(e)
    if isinstance(e, OSError) and not text.isascii():
        return f"{type(e).__name__}, Windows error {getattr(e, 'winerror', None) or e.errno}"
    return text
