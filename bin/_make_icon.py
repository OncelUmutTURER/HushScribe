"""HushScribe simgesini üretir.

    python3 bin/_make_icon.py [KAYNAK.png]

KAYNAK verilirse (proje sahibinin görseli, 2026-12-18) önce macOS simge
biçimine getirilir ve `assets/app-icon.png` (1024) yazılır:
  - zemini zaten saydamsa (kullanılan görsel böyle: yuvarlak kare 200…1848,
    dışı alfa 0) kare alfa kanalından bulunup kesilir, kenardaki yarı saydam
    kırıntılar (alfa < 16) temizlenir;
  - saydam değilse yuvarlak kare ölçülmüş bir kutu ve köşe yarıçapıyla gri
    zeminden kesilir (CROP / RADIUS; ilk denenen 2048'lik görsele göre);
  - kare Apple ızgarasındaki gibi 1024'lük tuvalde 824'e oturur ve altına
    yumuşak bir gölge düşer.
KAYNAK verilmezse var olan `assets/app-icon.png` kullanılır. Her iki durumda da:
  - `assets/HushScribe.icns`   uygulama paketi için (16…512, 1 MB sınırı için 1024 yok)
  - `assets/hushscribe-menu.png`  menüdeki sürüm satırı için (36 px = 18 pt @2x)
Kaynak görsel 6,8 MB olduğu için repoda değil; 1024'lük çıktı repoda.
"""
from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

ASSETS = Path(__file__).resolve().parent.parent / "assets"
CROP = (221, 221, 1827, 1827)       # kenar çizgisinin hemen dışı (ölçüldü)
RADIUS = 250                        # kaynak piksel


def from_source(src: Path) -> Image.Image:
    im = Image.open(src).convert("RGBA")
    alpha = im.split()[3]
    box = alpha.point(lambda v: 255 if v > 200 else 0).getbbox()
    if box and box != (0, 0, *im.size):
        sq = im.crop(box)
        r, g, b, a = sq.split()
        return _place(Image.merge("RGBA", (r, g, b, a.point(lambda v: 0 if v < 16 else v))))
    if im.size != (2048, 2048):
        raise SystemExit(f"HATA: {src} 2048×2048 değil ({im.size}); kesim kutusu o görsele göre ölçüldü.")
    sq = im.crop(CROP)
    n = sq.size[0]
    m = Image.new("L", (n * 4, n * 4), 0)
    ImageDraw.Draw(m).rounded_rectangle((0, 0, n * 4 - 1, n * 4 - 1), RADIUS * 4, fill=255)
    sq.putalpha(m.resize((n, n), Image.LANCZOS))
    return _place(sq)


def _place(sq: Image.Image) -> Image.Image:
    S, inner = 1024, 824
    pad = (S - inner) // 2
    icon = sq.resize((inner, inner), Image.LANCZOS)
    out = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    sh = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    sh.paste((0, 0, 0, 255), (pad, pad + 12), icon.split()[3].point(lambda a: int(a * 0.45)))
    out.alpha_composite(sh.filter(ImageFilter.GaussianBlur(14)))
    out.alpha_composite(icon, (pad, pad))
    return out


def _write_icns(icon: Image.Image, out: Path) -> None:
    """icns'i iconutil ile yazar, 1024 (512@2x) girdisi OLMADAN.

    1024 ile icns 1.6 MB oluyor ve _publishcheck.sh'ın 1 MB sınırını aşıyor;
    1024 yalnızca 512@2x Finder önizlemesi, macOS 512'yi büyütür. Pillow'un
    icns yazıcısı `sizes` argümanını yok sayıp hep 1024'ü de yazıyor (ölçüldü:
    sizes verilince de 1.62 MB), bu yüzden iconutil.
    """
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp) / "HushScribe.iconset"
        d.mkdir()
        for pt in (16, 32, 128, 256, 512):
            icon.resize((pt, pt), Image.LANCZOS).save(d / f"icon_{pt}x{pt}.png")
            if pt < 512:
                icon.resize((pt * 2, pt * 2), Image.LANCZOS).save(d / f"icon_{pt}x{pt}@2x.png")
        subprocess.run(["iconutil", "-c", "icns", str(d), "-o", str(out)], check=True)


def main() -> None:
    if len(sys.argv) > 1:
        icon = from_source(Path(sys.argv[1]).expanduser())
        icon.save(ASSETS / "app-icon.png")
    else:
        icon = Image.open(ASSETS / "app-icon.png").convert("RGBA")
    _write_icns(icon, ASSETS / "HushScribe.icns")
    # Menü simgesi: gölgesiz, kareye sıkı kırpılmış — 18 pt'de her piksel değerli.
    bbox = icon.split()[3].point(lambda a: 255 if a > 200 else 0).getbbox()
    icon.crop(bbox).resize((36, 36), Image.LANCZOS).save(ASSETS / "hushscribe-menu.png")
    print("yazıldı: assets/app-icon.png, assets/HushScribe.icns, assets/hushscribe-menu.png")


if __name__ == "__main__":
    main()
