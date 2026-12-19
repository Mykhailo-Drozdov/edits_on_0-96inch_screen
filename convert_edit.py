#!/usr/bin/env python3
"""
convert_edit.py — универсальный конвертер видео/картинки под OLED 128x64
Работает на твоём компьютере (не на ESP32!). Нужен Python + ffmpeg + Pillow.

УСТАНОВКА (один раз):
    pip install pillow numpy
    + установить ffmpeg (ffmpeg.org) и добавить в PATH

ИСПОЛЬЗОВАНИЕ:
    python convert_edit.py my_edit.mp4 --flash-budget 200000
    python convert_edit.py my_edit.mov --fps 8 --out frames.h

Что делает:
  1. Достаёт ВСЮ длину видео (не обрезает!), берёт кадры с заданным FPS.
  2. Каждый кадр вписывает в рамку 128x64 ЦЕЛИКОМ, сохраняя пропорции
     (letterbox/pillarbox — чёрные полосы по бокам или сверху/снизу,
     а не обрезание картинки).
  3. Конвертирует в чёрно-белый 1-бит с дизерингом (Floyd-Steinberg),
     чтобы было похоже на изображение, а не грубые пятна.
  4. Если всё не влезает в указанный бюджет флеш-памяти — автоматически
     уменьшает FPS (реже кадры), пока не влезет, и говорит, что сделал.
  5. Сохраняет результат как .h файл с массивом байт для ESP-IDF (чистый Си).
"""

import argparse
import math
import os
import subprocess
import sys
import tempfile

try:
    from PIL import Image
except ImportError:
    sys.exit("Нужен Pillow: pip install pillow")

W, H = 128, 64
BYTES_PER_FRAME = W * H // 8  # 1024 байта на кадр в формате SSD1306 (по страницам)


def extract_frames(video_path, fps, tmpdir):
    """Вызывает ffmpeg, чтобы вытащить кадры со всей длины видео на заданном fps."""
    pattern = os.path.join(tmpdir, "f_%06d.png")
    cmd = [
        "ffmpeg", "-y", "-i", video_path,
        "-vf", f"fps={fps}",
        pattern,
    ]
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if r.returncode != 0:
        sys.exit("Ошибка ffmpeg:\n" + r.stderr.decode(errors="ignore")[-2000:])
    files = sorted(f for f in os.listdir(tmpdir) if f.startswith("f_"))
    return [os.path.join(tmpdir, f) for f in files]


def get_duration(video_path):
    cmd = [
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", video_path,
    ]
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        return float(r.stdout.decode().strip())
    except Exception:
        return None


def fit_contain(img, target_w, target_h):
    """Вписывает картинку в target_w x target_h целиком, с чёрными полями
    (БЕЗ обрезки содержимого — не crop, а contain)."""
    src_w, src_h = img.size
    scale = min(target_w / src_w, target_h / src_h)
    new_w = max(1, round(src_w * scale))
    new_h = max(1, round(src_h * scale))
    resized = img.resize((new_w, new_h), Image.LANCZOS)

    canvas = Image.new("L", (target_w, target_h), color=0)
    off_x = (target_w - new_w) // 2
    off_y = (target_h - new_h) // 2
    canvas.paste(resized, (off_x, off_y))
    return canvas


def to_1bit_dither(img_gray):
    """Floyd-Steinberg дизеринг в 1 бит, чтобы сохранить ощущение полутонов."""
    return img_gray.convert("1", dither=Image.FLOYDSTEINBERG)


def pack_ssd1306(img_1bit):
    """Пакует 128x64 1-битное изображение в формат страниц SSD1306:
    8 страниц по 128 байт, в каждом байте бит = один пиксель по вертикали."""
    px = img_1bit.load()
    out = bytearray(BYTES_PER_FRAME)
    for page in range(H // 8):
        for x in range(W):
            b = 0
            for bit in range(8):
                y = page * 8 + bit
                if px[x, y]:  # белый пиксель = бит=1 (горит)
                    b |= (1 << bit)
            out[page * W + x] = b
    return bytes(out)


def process(video_path, fps, flash_budget, out_path, var_name):
    duration = get_duration(video_path)
    if duration is None:
        print("Не удалось определить длину видео, продолжаю всё равно...")

    with tempfile.TemporaryDirectory() as tmp:
        tried_fps = fps
        while True:
            print(f"Извлекаю кадры на {tried_fps} fps ...")
            frame_files = extract_frames(video_path, tried_fps, tmp)
            n = len(frame_files)
            total_bytes = n * BYTES_PER_FRAME
            print(f"  Кадров: {n}, это {total_bytes} байт "
                  f"({total_bytes/1024:.1f} KB) при бюджете {flash_budget/1024:.1f} KB")
            if total_bytes <= flash_budget or tried_fps <= 1:
                break
            # уменьшаем fps пропорционально, чтобы влезть в бюджет
            new_fps = max(1, math.floor(tried_fps * (flash_budget / total_bytes) * 0.95))
            if new_fps >= tried_fps:
                new_fps = tried_fps - 1
            tried_fps = new_fps
            for f in frame_files:
                os.remove(f)

        if duration:
            print(f"Итоговая длина ролика на экране: ~{n / tried_fps:.1f} сек "
                  f"(оригинал: {duration:.1f} сек, fps={tried_fps})")

        packed_frames = []
        for i, fpath in enumerate(frame_files):
            img = Image.open(fpath).convert("L")
            fitted = fit_contain(img, W, H)
            bw = to_1bit_dither(fitted)
            packed_frames.append(pack_ssd1306(bw))
            if i % 20 == 0:
                print(f"  обработано {i}/{n}")

    write_header(out_path, var_name, packed_frames, tried_fps)
    print(f"Готово: {out_path}")
    print(f"FPS={tried_fps}, кадров={len(packed_frames)}, "
          f"размер={len(packed_frames)*BYTES_PER_FRAME} байт")


def write_header(out_path, var_name, frames, fps):
    with open(out_path, "w") as f:
        f.write("// Автоматически сгенерировано convert_edit.py\n")
        f.write("// НЕ редактировать руками — просто подключи в проект\n")
        f.write("#pragma once\n#include <stdint.h>\n\n")
        f.write(f"#define {var_name.upper()}_FPS {fps}\n")
        f.write(f"#define {var_name.upper()}_FRAME_COUNT {len(frames)}\n")
        f.write(f"#define {var_name.upper()}_FRAME_BYTES {BYTES_PER_FRAME}\n\n")
        f.write(f"static const uint8_t {var_name}_data[{var_name.upper()}_FRAME_COUNT]"
                f"[{var_name.upper()}_FRAME_BYTES] = {{\n")
        for frame in frames:
            hex_bytes = ",".join(f"0x{b:02X}" for b in frame)
            f.write("  {" + hex_bytes + "},\n")
        f.write("};\n")


def main():
    ap = argparse.ArgumentParser(description="Конвертер видео в кадры для OLED 128x64")
    ap.add_argument("video", help="путь к видео (любое расширение, любая длина)")
    ap.add_argument("--fps", type=int, default=10,
                     help="желаемый FPS (по умолчанию 10, сам уменьшится если не влезет)")
    ap.add_argument("--flash-budget", type=int, default=200_000,
                     help="сколько байт флеш-памяти разрешено занять под кадры (по умолчанию 200000)")
    ap.add_argument("--out", default="edit_frames.h", help="имя выходного .h файла")
    ap.add_argument("--var", default="edit", help="имя переменной/массива в коде")
    args = ap.parse_args()

    process(args.video, args.fps, args.flash_budget, args.out, args.var)


if __name__ == "__main__":
    main()
