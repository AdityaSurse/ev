"""Render the floating widget's orb from the v3 orb (frontend/src/lib/neuralOrb.ts).

Needs the frontend dev server (default http://127.0.0.1:5174) and Playwright + Edge.
Writes one looping WebP per look to src/ev/widget_orb/; re-run after orb changes.

    python scripts/make_widget_orb.py [vite_url]
"""

import base64
import io
import sys
from pathlib import Path

from PIL import Image
from playwright.sync_api import sync_playwright

VITE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:5174"
OUT = Path(__file__).resolve().parents[1] / "src" / "ev" / "widget_orb"
SIZE, RENDER = 192, 480  # stored size (96 px at 200 % scale); drawn larger, then shrunk
CROP = 0.75
N, SEAM = 48, 12  # frames per loop; the last SEAM frames fade into the first ones
# widget look -> (orb state, accent, seconds per frame as played, voice level)
LOOKS = {
    "idle": ("idle", "#0A84FF", 0.14, 0),
    "hearing": ("listen", "#5AC8FA", 0.07, 0.35),
    "thinking": ("normal", "#0060DF", 0.07, 0),
    "speaking": ("speak", "#0A84FF", 0.07, 0.5),
    "error": ("error", "#FF9F0A", 0.14, 0),
}

JS = """async ([state, accent, dt, voice, n, px]) => {
  const { NeuralOrb } = await import('/src/lib/neuralOrb.ts');
  const { ORB_PARAMS } = await import('/src/lib/orbStates.ts');
  const c = document.createElement('canvas');
  c.width = c.height = px;
  const orb = NeuralOrb.create(c);
  if (!orb) throw new Error('no WebGL2');
  const params = new Float32Array(ORB_PARAMS[state]);
  const out = [];
  for (let i = -40; i < n; i++) {  // 40 frames to settle first
    const t = 10 + i * dt;
    const amp = voice * (0.6 + 0.4 * Math.abs(Math.sin(t * 7) * Math.sin(t * 2.3)));
    const listen = state === 'listen' ? amp : 0;
    orb.render({ t, dt, params, stateAge: 10 + i * dt, amp, listen,
                 sinceWake: Infinity, sinceDone: Infinity, accent });
    if (i >= 0) out.push(c.toDataURL('image/png'));
  }
  orb.dispose?.();
  return out;
}"""


def frame(url: str) -> Image.Image:
    src = Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))).convert("RGBA")
    img = Image.new(
        "RGB", src.size
    )  # the canvas is see-through: flatten its glow onto black
    img.paste(src, mask=src)
    m = round(
        RENDER * (1 - CROP) / 2
    )  # the orb fills about half its canvas: frame it closer
    img = img.crop((m, m, RENDER - m, RENDER - m)).resize((SIZE, SIZE), Image.LANCZOS)
    # the orb floats on nothing: dark reads as see-through, the glow as solid
    img.putalpha(
        img.convert("L").point(lambda v: 0 if v < 8 else min(255, int(v * 1.7)))
    )
    return img


def main() -> None:
    OUT.mkdir(exist_ok=True)
    with sync_playwright() as p:
        if sys.platform == "win32":
            b = p.chromium.launch(
                channel="msedge", args=["--use-angle=d3d11", "--ignore-gpu-blocklist"]
            )
        else:
            pw_args = [
                "--use-gl=angle",
                "--use-angle=swiftshader-webgl",
                "--enable-unsafe-swiftshader",
                "--ignore-gpu-blocklist",
            ]
            exe = None
            cache = Path.home() / "Library" / "Caches" / "ms-playwright"
            for pat in (
                "chromium_headless_shell-*/chrome-headless-shell-*/chrome-headless-shell",
                "chromium-*/chrome-*/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
            ):
                matches = sorted(cache.glob(pat))
                if matches:
                    exe = str(matches[-1])
                    break
            b = p.chromium.launch(
                executable_path=exe,
                channel=None if exe else "chrome",
                args=pw_args,
            )
        page = b.new_page()
        page.goto(VITE)
        for name, (state, accent, dt, voice) in LOOKS.items():
            raw = [
                frame(u)
                for u in page.evaluate(JS, [state, accent, dt, voice, N + SEAM, RENDER])
            ]
            loop = [
                Image.blend(raw[N + i], raw[i], i / SEAM) if i < SEAM else raw[i]
                for i in range(N)
            ]
            path = OUT / f"{name}.webp"
            loop[0].save(
                path,
                save_all=True,
                append_images=loop[1:],
                duration=int(dt * 1000),
                loop=0,
                lossless=False,
                quality=85,
            )
            print(f"{path.name}: {path.stat().st_size // 1024} KB")
        b.close()


if __name__ == "__main__":
    main()
