"""Draws the Talk to Claude icon: a terracotta tile, a cream microphone, and sound waves."""
import sys

from PIL import Image, ImageDraw, ImageFilter

S = 1024  # draw big, scale down for each icon size
TILE_TOP, TILE_BOTTOM = (231, 140, 104), (196, 96, 64)   # warm terracotta gradient
CREAM, CREAM_SOFT = (250, 246, 238), (250, 246, 238, 150)


def draw():
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))

    # Tile with a soft vertical gradient and rounded corners.
    grad = Image.new("RGBA", (S, S))
    gd = ImageDraw.Draw(grad)
    for y in range(S):
        t = y / (S - 1)
        gd.line([(0, y), (S, y)], fill=tuple(int(a + (b - a) * t) for a, b in zip(TILE_TOP, TILE_BOTTOM)) + (255,))
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle([40, 40, S - 40, S - 40], radius=220, fill=255)
    img.paste(grad, (0, 0), mask)

    # Subtle top highlight for a glossy feel.
    shine = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(shine).ellipse([-200, -620, S + 200, 430], fill=(255, 255, 255, 40))
    shine_mask = Image.composite(shine, Image.new("RGBA", (S, S), (0, 0, 0, 0)), mask)
    img = Image.alpha_composite(img, shine_mask)

    d = ImageDraw.Draw(img)
    cx = S // 2

    # Soft shadow under the microphone.
    shadow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    sd.rounded_rectangle([cx - 105, 250, cx + 105, 600], radius=105, fill=(90, 35, 15, 90))
    shadow = shadow.filter(ImageFilter.GaussianBlur(22))
    img = Image.alpha_composite(img, Image.composite(shadow, Image.new("RGBA", (S, S)), mask).transform(
        (S, S), Image.AFFINE, (1, 0, 0, 0, 1, -14)))
    d = ImageDraw.Draw(img)

    # Microphone capsule, cradle, stem and base.
    d.rounded_rectangle([cx - 100, 230, cx + 100, 580], radius=100, fill=CREAM)
    d.arc([cx - 165, 330, cx + 165, 660], start=0, end=180, fill=CREAM, width=34)
    d.line([(cx, 660), (cx, 750)], fill=CREAM, width=34)
    d.rounded_rectangle([cx - 105, 740, cx + 105, 776], radius=18, fill=CREAM)

    # Grille slots on the capsule.
    for y in (330, 390, 450):
        d.rounded_rectangle([cx - 52, y, cx + 52, y + 18], radius=9, fill=(214, 120, 86))

    # Sound waves on both sides: listening.
    for i, (r, alpha) in enumerate([(250, 255), (330, 170), (410, 95)]):
        col = CREAM[:3] + (alpha,)
        box = [cx - r, 405 - r, cx + r, 405 + r]
        wave = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        wd = ImageDraw.Draw(wave)
        wd.arc(box, start=-38, end=38, fill=col, width=30)
        wd.arc(box, start=142, end=218, fill=col, width=30)
        img = Image.alpha_composite(img, Image.composite(wave, Image.new("RGBA", (S, S)), mask))

    return img


if __name__ == "__main__":
    out_dir = sys.argv[1]
    icon = draw()
    icon.resize((512, 512), Image.LANCZOS).save(f"{out_dir}\\talk_to_claude.png")
    icon.save(f"{out_dir}\\talk_to_claude.ico",
              sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (24, 24), (16, 16)])
    print("saved")
