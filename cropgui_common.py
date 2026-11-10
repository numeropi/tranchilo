#    a part of cropgui, a graphical front-end for lossless jpeg cropping
#    Copyright (C) 2009 Jeff Epler <jepler@unpythonic.net>
#    This program is free software; you can redistribute it and/or modify
#    it under the terms of the GNU General Public License as published by
#    the Free Software Foundation; either version 2 of the License, or
#    (at your option) any later version.
#
#    This program is distributed in the hope that it will be useful,
#    but WITHOUT ANY WARRANTY; without even the implied warranty of
#    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#    GNU General Public License for more details.
#
#    You should have received a copy of the GNU General Public License
#    along with this program; if not, write to the Free Software
#    Foundation, Inc., 59 Temple Place, Suite 330, Boston, MA  02111-1307  USA
from collections import namedtuple

from PIL import Image
from PIL import ImageFilter
from PIL import ImageDraw
import platform
import shutil
import subprocess
import threading
import queue
import os
import math

def getoutput(c):
    p = subprocess.Popen(c, shell=isinstance(c, str), stdout=subprocess.PIPE)
    stdout, stderr = p.communicate()
    return stdout


def _(s): return s  # TODO: i18n

(
    DRAG_NONE,
    DRAG_TL, DRAG_T, DRAG_TR,
    DRAG_L,  DRAG_C, DRAG_R,
    DRAG_BL, DRAG_B, DRAG_BR,
    DRAG_SPLIT,
    DRAG_DESKEW,
    DRAG_CROP_SHAPE,
) = list(range(13))

DEFAULT_SPLIT_POINTS = ((0.5, 0.0), (0.5, 1.0))
# Closed polygon in crop-relative coords (TL → TR → BR → BL).
DEFAULT_CROP_SHAPE = ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0))


POPULAR_FORMATS = ((1, 1), (4, 3), (3, 2), (16, 9))

def closest_ratio(ratio, formats=POPULAR_FORMATS):
    n, d = min(formats, key=lambda f: abs(f[0]/f[1]-ratio))	# find the format closest to the ratio
    s = ratio*d-n
    return f'{n}{s:+.2f}', d

def describe_ratio(a, b):
    if a == 0 or b == 0: return "degenerate"
    if a > b:
        ratio = a*1./b
        f,d = closest_ratio(ratio)
        return f'{ratio:.2f}:1 | {f}:{d}'
    else:
        ratio = b*1./a
        f,d = closest_ratio(ratio)
        return f'1:{ratio:.2f} | {d}:{f}'

def clamp(value, low, high):
    if value < low: return low
    if high < value: return high
    return value

def nextPowerOf2(n):
    ceiln = math.ceil(n)
    # If the number already has exactly one bit set, it is a power of 2
    if (ceiln and not(ceiln & (ceiln - 1))):
        return ceiln
    # Otherwise it's the binary number with a 1 followed by bit_length zeros
    return 1 << ceiln.bit_length()


ZOOM_PERCENT_STEP = 2
# Toolbar −/+ and shortcuts: ±2% of original size.
ZOOM_UI_STEP = 2
ZOOM_MIN_PERCENT = 10
ZOOM_MAX_PERCENT = 400


def zoom_percent_from_scale(scale):
    """Nearest zoom step for a downscale factor (1.0 = 100%)."""
    try:
        s = float(scale)
    except (TypeError, ValueError):
        s = 1.0
    if s <= 0:
        s = 1.0
    pct = int(round((100.0 / s) / ZOOM_PERCENT_STEP) * ZOOM_PERCENT_STEP)
    return max(ZOOM_MIN_PERCENT, min(ZOOM_MAX_PERCENT, pct))


def scale_from_zoom_percent(percent):
    """Downscale factor for a display size percent (100 → 1.0, 200 → 0.5)."""
    pct = max(ZOOM_MIN_PERCENT, min(ZOOM_MAX_PERCENT, int(percent)))
    return 100.0 / float(pct)


def fit_zoom_percent(image_w, image_h, max_w, max_h):
    """Largest zoom step that fits the image inside max_w x max_h."""
    if image_w <= 0 or image_h <= 0:
        return 100
    pct = min(
        float(ZOOM_MAX_PERCENT),
        100.0 * float(max_w) / float(image_w),
        100.0 * float(max_h) / float(image_h),
    )
    fit = max(ZOOM_MIN_PERCENT, int(pct // ZOOM_PERCENT_STEP) * ZOOM_PERCENT_STEP)
    while fit > ZOOM_MIN_PERCENT:
        tw = image_w * fit / 100.0
        th = image_h * fit / 100.0
        if tw <= max_w + 1 and th <= max_h + 1:
            break
        fit -= ZOOM_PERCENT_STEP
    return fit


def fit_zoom_percent_to_height(image_w, image_h, max_h, max_w=None):
    """Zoom so image height fills max_h (width may scroll horizontally).

    Default open zoom: the full image height uses the visible viewport height.
    May exceed 100% for short images. Snaps to ZOOM_UI_STEP.
    """
    if image_h <= 0 or max_h <= 0:
        return 100
    avail_h = float(max_h)
    # If the width will overflow, a horizontal scrollbar reduces usable height.
    if max_w is not None and max_w > 0:
        raw = 100.0 * avail_h / float(image_h)
        if image_w * raw / 100.0 > float(max_w) + 1:
            avail_h = max(32.0, avail_h - 18.0)
    pct = 100.0 * avail_h / float(image_h)
    fit = int(round(pct / float(ZOOM_UI_STEP)) * ZOOM_UI_STEP)
    fit = max(ZOOM_MIN_PERCENT, min(ZOOM_MAX_PERCENT, fit))
    while fit > ZOOM_MIN_PERCENT:
        if image_h * fit / 100.0 <= avail_h + 1:
            break
        fit -= ZOOM_UI_STEP
    return fit


def thumbnail_size_for_zoom(image_w, image_h, percent):
    """Pixel size of the display thumbnail at the given zoom percent."""
    pct = max(ZOOM_MIN_PERCENT, min(ZOOM_MAX_PERCENT, int(percent)))
    return (
        max(1, int(image_w * pct / 100.0)),
        max(1, int(image_h * pct / 100.0)),
    )


def make_zoom_thumbnail(image, percent):
    """Build a display image at the given zoom percent (supports >100%)."""
    size = thumbnail_size_for_zoom(image.size[0], image.size[1], percent)
    if int(percent) >= 100:
        if size == image.size:
            return image.copy()
        try:
            resample = Image.Resampling.LANCZOS
        except AttributeError:
            resample = getattr(Image, "LANCZOS", Image.BICUBIC)
        return image.resize(size, resample)
    out = image.copy()
    out.thumbnail(size)
    return out

def get_cropspec(image, corners, rotation):
    t, l, r, b = corners
    w = r - l
    h = b - t
    # Technically these parameters should straightforwardly produce perfect
    # crops, but jpegtran is broken here in two regards: (1) it doesn't
    # recognise perfect rotated crops as such, so the '-perfect' switch
    # erroneously rejects correctly iMCU-aligned rotate-and-crop commands, and
    # (2) it mistakenly rounds out crops on rotated/flipped images so that even
    # the bottom right corner is iMCU-aligned.  Sigh.  Adding the 'f' suffixes
    # to the dimensions here at least solves (2), and seems to produce the same
    # results as you get by manually constructing a pipeline of '-perfect'
    # command lines.
    if image.format == "JPEG" or image.format == "MPO":
        return "%dfx%df+%d+%d" % (w, h, l, t)
    else:
        return "%dx%d+%d+%d" % (w, h, l, t)


# Map Pillow TIFF compression names to ImageMagick -compress values.
# Without this, convert writes uncompressed TIFFs that are many times larger
# than JPEG-compressed sources.
_IMAGEMAGICK_COMPRESS = {
    "jpeg": "JPEG",
    "tiff_jpeg": "JPEG",
    "lzw": "LZW",
    "tiff_lzw": "LZW",
    "packbits": "RLE",
    "tiff_adobe_deflate": "Zip",
    "tiff_deflate": "Zip",
    "deflate": "Zip",
    "ccitt_group4": "Group4",
    "group4": "Group4",
    "ccitt_group3": "Fax",
}

# Modes shown in Settings (value -> label). "preserve" copies from the source.
COMPRESS_MODES = (
    ("preserve", "Preserve source"),
    ("none", "None (uncompressed)"),
    ("JPEG", "JPEG"),
    ("LZW", "LZW"),
    ("Zip", "Zip"),
    ("RLE", "RLE"),
    ("Group4", "Group4"),
)

_CONFIG_DIR = os.path.join(
    os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")),
    "cropgui",
)
_CONFIG_FILE = os.path.join(_CONFIG_DIR, "settings.ini")

RECENT_MAX = 6

DEFAULT_SETTINGS = {
    "crop_subdir": False,
    "compress": "preserve",
    "split_fill_color": "#ffffff",
    "split_fill_missing": True,
    "guide_color": "#ffe678",
    "ask_resume_last": True,
    "show_toolbar": True,
    "show_statusbar": True,
    "recents": [],
}


def parse_hex_color(value):
    """Parse '#rrggbb' or 'rrggbb' into an (r, g, b) tuple."""
    s = (value or "").strip().lstrip("#")
    if len(s) != 6:
        return (255, 255, 255)
    try:
        return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
    except ValueError:
        return (255, 255, 255)


def format_hex_color(r, g, b):
    return "#%02x%02x%02x" % (
        clamp(int(r), 0, 255), clamp(int(g), 0, 255), clamp(int(b), 0, 255))


def color_for_image_mode(rgb, mode):
    """Adapt an (r, g, b) fill color to a PIL image mode."""
    r, g, b = rgb
    if mode == "RGB":
        return (r, g, b)
    if mode == "RGBA":
        return (r, g, b, 255)
    if mode == "L":
        return int(round(0.299 * r + 0.587 * g + 0.114 * b))
    if mode == "LA":
        return (int(round(0.299 * r + 0.587 * g + 0.114 * b)), 255)
    return 0


def rotate_image(img, angle_deg, expand=True, fill_rgb=(255, 255, 255)):
    """Rotate a PIL image; fillcolor matches the image mode (fixes L vs RGB)."""
    if abs(float(angle_deg)) < 1e-6:
        return img.copy()
    src = img
    # Modes that need a multi-element fillcolor must be handled explicitly;
    # convert anything else (P, CMYK, …) to RGB before rotating.
    if src.mode not in ("RGB", "RGBA", "L", "LA"):
        src = src.convert("RGB")
    fill = color_for_image_mode(fill_rgb, src.mode)
    return src.rotate(
        float(angle_deg), resample=Image.BICUBIC, expand=expand, fillcolor=fill)


def load_settings():
    """Load persistent settings from ~/.config/cropgui/settings.ini."""
    settings = dict(DEFAULT_SETTINGS)
    settings["recents"] = []
    try:
        import configparser
        cp = configparser.ConfigParser(interpolation=None)
        if not cp.read(_CONFIG_FILE):
            return settings
        if cp.has_section("cropgui"):
            settings["crop_subdir"] = cp.getboolean(
                "cropgui", "crop_subdir", fallback=settings["crop_subdir"]
            )
            compress = cp.get("cropgui", "compress", fallback=settings["compress"])
            if compress in dict(COMPRESS_MODES):
                settings["compress"] = compress
            color = cp.get(
                "cropgui", "split_fill_color",
                fallback=settings["split_fill_color"])
            settings["split_fill_color"] = format_hex_color(*parse_hex_color(color))
            if cp.has_option("cropgui", "split_fill_missing"):
                settings["split_fill_missing"] = cp.getboolean(
                    "cropgui", "split_fill_missing",
                    fallback=settings["split_fill_missing"])
            elif cp.has_option("cropgui", "split_ask_fill"):
                # Older builds stored "ask"; treat as fill-enabled default.
                settings["split_fill_missing"] = True
            guide = None
            if cp.has_option("cropgui", "guide_color"):
                guide = cp.get("cropgui", "guide_color")
            elif cp.has_option("cropgui", "crop_box_color"):
                guide = cp.get("cropgui", "crop_box_color")
            elif cp.has_option("cropgui", "split_line_color"):
                guide = cp.get("cropgui", "split_line_color")
            if guide is not None:
                settings["guide_color"] = format_hex_color(
                    *parse_hex_color(guide))
            if cp.has_option("cropgui", "ask_resume_last"):
                settings["ask_resume_last"] = cp.getboolean(
                    "cropgui", "ask_resume_last",
                    fallback=settings["ask_resume_last"])
            if cp.has_option("cropgui", "show_toolbar"):
                settings["show_toolbar"] = cp.getboolean(
                    "cropgui", "show_toolbar",
                    fallback=settings["show_toolbar"])
            if cp.has_option("cropgui", "show_statusbar"):
                settings["show_statusbar"] = cp.getboolean(
                    "cropgui", "show_statusbar",
                    fallback=settings["show_statusbar"])
        if cp.has_section("recents"):
            items = []
            for i in range(1, RECENT_MAX + 1):
                key = "path%d" % i
                if cp.has_option("recents", key):
                    path = cp.get("recents", key).strip()
                    if path:
                        items.append(path)
            settings["recents"] = items
    except Exception:
        pass
    return settings


def save_settings(settings):
    """Write settings to ~/.config/cropgui/settings.ini."""
    import configparser
    cp = configparser.ConfigParser(interpolation=None)
    cp["cropgui"] = {
        "crop_subdir": "true" if settings.get("crop_subdir") else "false",
        "compress": settings.get("compress", DEFAULT_SETTINGS["compress"]),
        "split_fill_color": format_hex_color(
            *parse_hex_color(settings.get(
                "split_fill_color", DEFAULT_SETTINGS["split_fill_color"]))),
        "split_fill_missing": "true" if settings.get(
            "split_fill_missing", True) else "false",
        "guide_color": format_hex_color(
            *parse_hex_color(settings.get(
                "guide_color", DEFAULT_SETTINGS["guide_color"]))),
        "ask_resume_last": "true" if settings.get(
            "ask_resume_last", True) else "false",
        "show_toolbar": "true" if settings.get(
            "show_toolbar", True) else "false",
        "show_statusbar": "true" if settings.get(
            "show_statusbar", True) else "false",
    }
    cp["recents"] = {}
    for i, path in enumerate(settings.get("recents") or [], start=1):
        if i > RECENT_MAX:
            break
        cp["recents"]["path%d" % i] = path
    os.makedirs(_CONFIG_DIR, exist_ok=True)
    with open(_CONFIG_FILE, "w") as f:
        cp.write(f)


def add_recent(settings, path):
    """Push path to the front of recents (max RECENT_MAX) and persist."""
    if not path:
        return
    path = os.path.abspath(os.path.expanduser(path))
    recents = [p for p in (settings.get("recents") or []) if p != path]
    recents.insert(0, path)
    settings["recents"] = recents[:RECENT_MAX]
    save_settings(settings)


def remove_recent(settings, path):
    """Drop a missing/invalid path from recents and persist."""
    if not path:
        return
    path = os.path.abspath(os.path.expanduser(path))
    recents = [p for p in (settings.get("recents") or []) if p != path]
    if recents == (settings.get("recents") or []):
        return
    settings["recents"] = recents
    save_settings(settings)


def imagemagick_compress_args(image, mode="preserve"):
    """Return ImageMagick -compress args according to settings mode."""
    if mode == "none":
        return ["-compress", "None"]
    if mode and mode != "preserve":
        return ["-compress", mode]
    compression = (getattr(image, "info", None) or {}).get("compression")
    if not compression:
        return []
    magick = _IMAGEMAGICK_COMPRESS.get(str(compression).lower())
    if not magick:
        return []
    return ["-compress", magick]


def ncpus():
    if os.path.exists("/proc/cpuinfo"):
        return open("/proc/cpuinfo").read().count("bogomips") or 1
    return 1
ncpus = ncpus()


_cpu_times_prev = None


def _read_cpu_times():
    """Return (idle, total) jiffies from /proc/stat, or None."""
    try:
        with open("/proc/stat", "r") as f:
            parts = f.readline().split()
        # cpu user nice system idle iowait irq softirq steal ...
        vals = [int(x) for x in parts[1:8]]
        idle = vals[3] + vals[4]
        total = sum(vals)
        return idle, total
    except (OSError, ValueError, IndexError):
        return None


def system_cpu_percent():
    """Approximate system-wide CPU usage percent (0–100).

    Needs two samples; the first call after reset returns 0.0.
    """
    global _cpu_times_prev
    cur = _read_cpu_times()
    if cur is None:
        return 0.0
    if _cpu_times_prev is None:
        _cpu_times_prev = cur
        return 0.0
    idle0, total0 = _cpu_times_prev
    idle1, total1 = cur
    _cpu_times_prev = cur
    d_total = total1 - total0
    if d_total <= 0:
        return 0.0
    d_idle = idle1 - idle0
    used = 100.0 * (1.0 - (float(d_idle) / float(d_total)))
    return max(0.0, min(100.0, used))


def system_ram_percent():
    """System RAM used percent from MemAvailable/MemTotal (0–100)."""
    total = None
    available = None
    try:
        with open("/proc/meminfo", "r") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    total = int(line.split()[1])
                elif line.startswith("MemAvailable:"):
                    available = int(line.split()[1])
                if total is not None and available is not None:
                    break
    except (OSError, ValueError, IndexError):
        return 0.0
    if not total or available is None:
        return 0.0
    used = 100.0 * (1.0 - (float(available) / float(total)))
    return max(0.0, min(100.0, used))


CropRequest = namedtuple(
    "CropRequest",
    ["image", "image_name", "corners", "rotation", "target", "split",
     "split_points", "split_fill", "split_fill_color", "save_from_memory",
     "crop_shape_points", "on_done"],
    defaults=(False, DEFAULT_SPLIT_POINTS, True, "#ffffff", False,
              DEFAULT_CROP_SHAPE, None),
)


def crop_shape_is_rectangular(points):
    """True when points match the default axis-aligned crop rectangle."""
    if not points or len(points) != len(DEFAULT_CROP_SHAPE):
        return False
    for (x, y), (dx, dy) in zip(points, DEFAULT_CROP_SHAPE):
        if abs(float(x) - dx) > 1e-9 or abs(float(y) - dy) > 1e-9:
            return False
    return True


def split_output_names(target):
    """Return paths for left (-A) and right (-B) halves of a cropped file."""
    root, ext = os.path.splitext(target)
    return root + "-A" + ext, root + "-B" + ext


def format_byte_size(n):
    """Human-readable byte size for error messages."""
    n = max(int(n), 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            if unit == "B":
                return "%d %s" % (n, unit)
            return "%.1f %s" % (n, unit)
        n /= 1024.0


def disk_free_bytes(path):
    """Free bytes on the filesystem that will hold path."""
    directory = path if os.path.isdir(path) else (os.path.dirname(path) or ".")
    directory = directory or "."
    # Ensure the directory exists so disk_usage can resolve it.
    if not os.path.isdir(directory):
        directory = os.path.dirname(directory) or "."
    return shutil.disk_usage(directory).free


def estimate_save_bytes(image_name, image, target, do_split=False):
    """Conservative estimate of free space needed before writing outputs."""
    try:
        src_size = os.path.getsize(image_name)
    except OSError:
        w = max(getattr(image, "width", 0) or 0, 1)
        h = max(getattr(image, "height", 0) or 0, 1)
        bands = len(getattr(image, "mode", "RGB") or "RGB")
        src_size = w * h * max(bands, 1)

    # jpegtran/convert output is usually <= source; keep headroom for
    # temp files, exiftool rewrite, and filesystem block rounding.
    headroom = max(1024 * 1024, src_size // 10)
    if do_split:
        # Combined crop + A + B can coexist briefly before the combined
        # file is removed.
        needed = src_size * 3 + headroom
    else:
        needed = src_size + headroom

    try:
        if os.path.isfile(target):
            needed = max(needed - os.path.getsize(target), headroom)
    except OSError:
        pass
    return needed


def require_disk_space(target, needed):
    """Raise OSError if the destination filesystem has too little free space."""
    try:
        free = disk_free_bytes(target)
    except OSError as detail:
        raise OSError(_("Could not check free disk space: %s") % detail)
    if free < needed:
        raise OSError(
            _("Not enough free disk space to save.\n"
              "Need about %s free, but only %s is available.\n"
              "Free some space and try again (nothing was written).")
            % (format_byte_size(needed), format_byte_size(free)))
    return free


def crop_output_paths(image_name, crop_subdir=False):
    """Return (crop_path, split_a, split_b) for the default save location."""
    image_name = os.path.abspath(image_name)
    base = os.path.basename(image_name)
    dirname = os.path.dirname(image_name)
    root, ext = os.path.splitext(base)
    if crop_subdir:
        target = os.path.join(dirname, "crop", base)
    else:
        if root.endswith("-crop"):
            crop_name = root + ext
        else:
            crop_name = root + "-crop" + ext
        target = os.path.join(dirname, crop_name)
    target_a, target_b = split_output_names(target)
    return target, target_a, target_b


def crop_output_status(image_name, crop_subdir=False):
    """Return 'split', 'crop', or None based on existing output files."""
    target, target_a, target_b = crop_output_paths(image_name, crop_subdir)
    if os.path.isfile(target_a) or os.path.isfile(target_b):
        return "split"
    if os.path.isfile(target):
        return "crop"
    return None


def existing_crop_outputs(image_name, crop_subdir=False):
    """Return existing crop/split output paths for image_name (A/B first)."""
    target, target_a, target_b = crop_output_paths(image_name, crop_subdir)
    found = []
    for path in (target_a, target_b):
        if os.path.isfile(path):
            found.append(path)
        else:
            # Diagonal split may have written PNG when transparency was needed.
            root, ext = os.path.splitext(path)
            if ext.lower() in (".jpg", ".jpeg"):
                png = root + ".png"
                if os.path.isfile(png):
                    found.append(png)
    if found:
        return found
    if os.path.isfile(target):
        return [target]
    return []


def crop_output_mtime(image_name, crop_subdir=False):
    """Newest mtime among crop/split outputs for image_name, or None."""
    best = None
    for path in crop_output_paths(image_name, crop_subdir):
        try:
            m = os.path.getmtime(path)
        except OSError:
            continue
        if best is None or m > best:
            best = m
    return best


def last_changed_image_index(names, crop_subdir=False):
    """Index of the source whose crop/split output was modified last, or None."""
    best_i = None
    best_m = None
    for i, path in enumerate(names):
        m = crop_output_mtime(path, crop_subdir)
        if m is None:
            continue
        if best_m is None or m > best_m:
            best_m = m
            best_i = i
    return best_i


class CropTask(object):
    def __init__(self, log):
        self.log = log
        self.compress_mode = DEFAULT_SETTINGS["compress"]
        self.tasks = queue.Queue()
        self.threads = set(self.create_task() for i in range(ncpus))
        for t in self.threads: t.start()

    def done(self):
        for t in self.threads:
            self.tasks.put(None)
        for t in self.threads:
            t.join()

    def create_task(self):
        return threading.Thread(target=self.runner)

    def count(self):
        return len(self.tasks) + len(self.threads)

    def add(self, task):
        self.tasks.put(task)

    def _run_write_command(self, command):
        """Run an external write command; raise OSError on failure."""
        try:
            rc = subprocess.call(command)
        except OSError as detail:
            raise OSError(
                _("Failed to run %s: %s") % (command[0], detail))
        if rc != 0:
            raise OSError(
                _("Command failed (exit %d):\n%s")
                % (rc, " ".join(command)))

    def _ensure_written(self, path):
        if not os.path.isfile(path):
            raise OSError(_("Output file was not created: %s") % path)
        try:
            size = os.path.getsize(path)
        except OSError as detail:
            raise OSError(_("Could not read output %s: %s") % (path, detail))
        if size <= 0:
            raise OSError(_("Output file is empty: %s") % path)
        # Catch truncated JPEG/PNG left behind when the disk fills mid-write.
        try:
            with Image.open(path) as im:
                im.verify()
        except Exception as detail:
            raise OSError(
                _("Output file is incomplete or corrupt (%s): %s")
                % (path, detail))

    def _cleanup_failed_outputs(self, target, do_split=False):
        """Remove partial outputs so a failed save does not leave a bad file."""
        paths = [target]
        if do_split:
            a, b = split_output_names(target)
            paths.extend((a, b))
            for p in (a, b, target):
                root, ext = os.path.splitext(p)
                if ext.lower() in (".jpg", ".jpeg"):
                    paths.append(root + ".png")
        for path in paths:
            try:
                if os.path.isfile(path):
                    os.remove(path)
            except OSError:
                pass

    def _report_save_error(self, shortname, detail):
        msg = _("Could not save %s:\n%s") % (shortname, detail)
        self.log.log(msg)
        show_error = getattr(self.log, 'show_error', None)
        if show_error is not None:
            show_error(msg, title=_("Save error"))

    def runner(self):
        while 1:
            task = self.tasks.get()
            if task is None:
                break
            image = task.image
            image_name = task.image_name
            rotation_int = task.rotation
            target = task.target
            shortname = os.path.basename(target)
            self.log.progress(_("Cropping to %s") % shortname)
            started_write = False
            ok = False

            try:
                needed = estimate_save_bytes(
                    image_name, image, target, do_split=bool(task.split))
                require_disk_space(target, needed)

                t, l, r, b = task.corners
                cropspec = get_cropspec(image, task.corners, rotation_int)

                if rotation_int == 3:
                    rotation = "180"
                elif rotation_int == 6:
                    rotation = "90"
                elif rotation_int == 8:
                    rotation = "270"
                else:
                    rotation = "none"

                # In-memory deskew (or other raster edits): crop with PIL — the
                # on-disk file no longer matches the working pixels.
                if getattr(task, "save_from_memory", False):
                    started_write = True
                    self._save_crop_from_memory(task)
                # Copy file if no cropping or rotation.
                elif (r + b - l - t) == (image.width + image.height) and rotation == "none":
                    command = ["nice", "cp", image_name, target]
                    if platform.system() == 'Windows':
                        command = ["copy", image_name, target]
                    print(" ".join(command))
                    started_write = True
                    self._run_write_command(command)
                    self._ensure_written(target)
                # JPEG crop uses jpegtran
                elif image.format == "JPEG" or image.format == "MPO":
                    command = ["nice", "jpegtran"]
                    if platform.system() == 'Windows':
                        command = ["jpegtran"]
                    if rotation != "none":
                        command += ["-rotate", rotation]
                    command += [
                        "-copy", "all",
                        "-crop", cropspec,
                        "-outfile", target,
                        image_name,
                    ]
                    print(" ".join(command))
                    started_write = True
                    self._run_write_command(command)
                    self._ensure_written(target)
                # All other images use ImageMagick convert.
                else:
                    command = ["nice", "convert"]
                    if platform.system() == 'Windows':
                        command = ["magick"]
                    if rotation != "none":
                        command += ["-rotate", rotation]
                    command += [
                        image_name, "-crop", cropspec, '+repage',
                    ] + imagemagick_compress_args(
                        image, self.compress_mode) + [target]
                    print(" ".join(command))
                    started_write = True
                    self._run_write_command(command)
                    self._ensure_written(target)

                if not getattr(task, "save_from_memory", False):
                    subprocess.call(
                        ["exiftool", "-overwrite_original", "-Orientation=1",
                         "-ifd1:all=", "-n", target],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    shape = getattr(
                        task, "crop_shape_points", None) or DEFAULT_CROP_SHAPE
                    if not crop_shape_is_rectangular(shape):
                        self.apply_crop_shape_fill(
                            target, shape,
                            fill=task.split_fill,
                            fill_color=task.split_fill_color)
                if task.split:
                    self.split_cropped(
                        target, image, task.split_points,
                        split_fill=task.split_fill,
                        split_fill_color=task.split_fill_color)
                else:
                    self.log.log(_("Cropped to %s") % shortname)
                ok = True
            except (OSError, IOError, ValueError) as detail:
                if started_write:
                    self._cleanup_failed_outputs(target, do_split=bool(task.split))
                self._report_save_error(shortname, detail)
            finally:
                on_done = task.on_done
                if on_done is not None:
                    try:
                        on_done(ok)
                    except Exception:
                        pass

    def _save_crop_from_memory(self, task):
        """Crop/rotate a working PIL image to target (deskew-in-memory path)."""
        img = task.image
        if img is None:
            raise ValueError(_("No in-memory image to save"))
        rotation_int = task.rotation
        # jpegtran: 90 = CW, 270 = CCW. PIL ROTATE_90 = CCW, ROTATE_270 = CW.
        if rotation_int == 3:
            img = img.transpose(Image.ROTATE_180)
        elif rotation_int == 6:
            img = img.transpose(Image.ROTATE_270)
        elif rotation_int == 8:
            img = img.transpose(Image.ROTATE_90)
        else:
            img = img.copy()
        t, l, r, b = task.corners
        l = max(0, int(l))
        t = max(0, int(t))
        r = min(img.size[0], int(r))
        b = min(img.size[1], int(b))
        if r <= l or b <= t:
            raise ValueError(_("Invalid crop rectangle"))
        cropped = img.crop((l, t, r, b))
        shape = getattr(task, "crop_shape_points", None) or DEFAULT_CROP_SHAPE
        if not crop_shape_is_rectangular(shape):
            cropped = self._mask_crop_shape(
                cropped, shape,
                fill=task.split_fill,
                fill_color=task.split_fill_color)
        target = task.target
        ext = os.path.splitext(target)[1].lower()
        save_kw = {}
        fmt = None
        if ext in (".jpg", ".jpeg"):
            fmt = "JPEG"
            if cropped.mode not in ("RGB", "L"):
                cropped = cropped.convert("RGB")
            save_kw["quality"] = 95
        elif ext == ".png":
            fmt = "PNG"
        elif ext in (".tif", ".tiff"):
            fmt = "TIFF"
        if fmt:
            cropped.save(target, format=fmt, **save_kw)
        else:
            cropped.save(target, **save_kw)
        self._ensure_written(target)
        if fmt == "JPEG":
            subprocess.call(
                ["exiftool", "-overwrite_original", "-Orientation=1",
                 "-ifd1:all=", "-n", target],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

    def _crop_shape_pixel_points(self, size, crop_shape_points):
        """Map crop-relative shape fractions to pixel coords inside size."""
        width, height = size
        y1 = max(height - 1, 0)
        x1 = max(width - 1, 0)
        pts = []
        for xf, yf in crop_shape_points:
            px = clamp(int(round(width * clamp(float(xf), 0.0, 1.0))), 0, x1)
            py = clamp(int(round(height * clamp(float(yf), 0.0, 1.0))), 0, y1)
            pts.append((px, py))
        if len(pts) < 3:
            pts = [(0, 0), (x1, 0), (x1, y1), (0, y1)]
        return pts

    def _mask_crop_shape(self, cropped, crop_shape_points,
                         fill=True, fill_color="#ffffff"):
        """Keep polygon pixels; fill (or transparency) the rest of the rectangle."""
        pts = self._crop_shape_pixel_points(cropped.size, crop_shape_points)
        fill_rgb = parse_hex_color(fill_color)
        result = self._split_polygon_side(
            cropped, pts, fill_rgb, empty=not fill)
        if result is None:
            raise OSError(_("Crop shape failed: empty polygon"))
        return result

    def apply_crop_shape_fill(self, target, crop_shape_points,
                              fill=True, fill_color="#ffffff"):
        """Re-write a rectangular crop with trapezoid/polygon mask + fill."""
        try:
            cropped = Image.open(target)
        except IOError as detail:
            raise OSError(
                _("Crop shape failed: could not open %s: %s") % (target, detail))
        shaped = self._mask_crop_shape(
            cropped, crop_shape_points, fill=fill, fill_color=fill_color)
        out = self._save_split_image(shaped, target, cropped)
        # Transparency may force JPEG → PNG; drop the unused JPEG.
        if out != target and os.path.isfile(target):
            try:
                os.remove(target)
            except OSError:
                pass
        return out

    def _split_polygon_side(self, cropped, polygon, fill_rgb, empty=False):
        """Return one side of a split as a rectangular image.

        With empty=False, missing pixels use fill_rgb.
        With empty=True, missing pixels are transparent (RGBA).
        The result is still the full cropped.size; callers may crop it
        to the split bounding box.
        """
        mask = Image.new('1', cropped.size, 0)
        ImageDraw.Draw(mask).polygon(polygon, fill=1)
        if mask.getbbox() is None:
            return None
        if empty:
            src = cropped if cropped.mode == 'RGBA' else cropped.convert('RGBA')
            side = Image.new('RGBA', cropped.size, (0, 0, 0, 0))
            side.paste(src, mask=mask)
            return side
        fill = color_for_image_mode(fill_rgb, cropped.mode)
        side = Image.new(cropped.mode, cropped.size, fill)
        side.paste(cropped, mask=mask)
        return side

    def _save_split_image(self, image, path, source):
        ext = os.path.splitext(path)[1].lower()
        kwargs = {}
        if image.mode == 'RGBA' and ext in ('.jpg', '.jpeg'):
            # Transparency cannot be stored in JPEG; write PNG instead.
            path = os.path.splitext(path)[0] + '.png'
            ext = '.png'
        if ext in ('.jpg', '.jpeg'):
            kwargs['quality'] = 95
            if 'exif' in getattr(source, 'info', {}):
                kwargs['exif'] = source.info['exif']
            if image.mode not in ('RGB', 'L'):
                image = image.convert('RGB')
        elif ext == '.png':
            kwargs['optimize'] = True
        try:
            image.save(path, **kwargs)
        except (OSError, IOError) as detail:
            raise OSError(_("Could not write %s: %s") % (path, detail))
        self._ensure_written(path)
        subprocess.call(
            ["exiftool", "-overwrite_original", "-Orientation=1", "-ifd1:all=", "-n", path],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return path

    def split_cropped(self, target, source_image, split_points=None,
                      split_fill=True, split_fill_color="#ffffff"):
        """Split a cropped image into left (-A) and right (-B), then remove target.

        split_points is a sequence of (x, y) fractions of width/height (0..1),
        ordered top-to-bottom, defining the cut polyline.
        For non-vertical cuts, missing areas are filled with split_fill_color
        (or left transparent when split_fill is False). Each side is cropped
        to the split bounding box: A is only as wide as the rightmost vertex,
        B starts at the leftmost vertex.
        """
        try:
            cropped = Image.open(target)
        except IOError as detail:
            raise OSError(
                _("Split failed: could not open %s: %s") % (target, detail))

        if not split_points:
            split_points = DEFAULT_SPLIT_POINTS

        width, height = cropped.size
        y1 = max(height - 1, 0)
        pts = []
        for xf, yf in split_points:
            px = clamp(int(round(width * clamp(xf, 0.0, 1.0))), 0, width - 1 if width else 0)
            py = clamp(int(round(y1 * clamp(yf, 0.0, 1.0))), 0, y1)
            pts.append((px, py))
        if len(pts) < 2:
            pts = [(width // 2, 0), (width // 2, y1)]
        pts[0] = (pts[0][0], 0)
        pts[-1] = (pts[-1][0], y1)

        target_a, target_b = split_output_names(target)
        is_jpeg = cropped.format in ("JPEG", "MPO") or source_image.format in ("JPEG", "MPO")
        xs = [p[0] for p in pts]
        vertical = max(xs) - min(xs) <= 1
        mid = (min(xs) + max(xs)) // 2
        fill_rgb = parse_hex_color(split_fill_color)

        # Fast lossless path only for a vertical cut (jpegtran / convert crop).
        if vertical:
            round_x, _round_y = image_round(cropped)
            if round_x > 1:
                mid = (mid // round_x) * round_x
            if mid <= 0 or mid >= width:
                raise OSError(_("Split failed: crop region is too narrow"))

            for path, cropspec in (
                (target_a, ("%dfx%df+0+0" if is_jpeg else "%dx%d+0+0") % (mid, height)),
                (target_b, ("%dfx%df+%d+0" if is_jpeg else "%dx%d+%d+0") % (width - mid, height, mid)),
            ):
                if is_jpeg:
                    command = ["nice", "jpegtran"]
                    if platform.system() == 'Windows':
                        command = ["jpegtran"]
                    command += [
                        "-copy", "all",
                        "-crop", cropspec,
                        "-outfile", path,
                        target,
                    ]
                else:
                    command = ["nice", "convert"]
                    if platform.system() == 'Windows':
                        command = ["magick"]
                    command += [
                        target, "-crop", cropspec, '+repage',
                    ] + imagemagick_compress_args(cropped, self.compress_mode) + [path]
                print(" ".join(command))
                self._run_write_command(command)
                self._ensure_written(path)
                subprocess.call(
                    ["exiftool", "-overwrite_original", "-Orientation=1", "-ifd1:all=", "-n", path],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            out_a, out_b = target_a, target_b
        else:
            min_x = min(xs)
            max_x = max(xs)
            left = self._split_polygon_side(
                cropped, [(0, 0)] + pts + [(0, y1)],
                fill_rgb, empty=not split_fill)
            right = self._split_polygon_side(
                cropped, pts + [(width - 1, y1), (width - 1, 0)],
                fill_rgb, empty=not split_fill)
            if left is None or right is None:
                raise OSError(_("Split failed: empty region after diagonal cut"))
            # Tight bounding boxes: A only to the rightmost vertex, B from
            # the leftmost vertex (fill does not use the full crop width).
            left = left.crop((0, 0, max_x + 1, height))
            right = right.crop((min_x, 0, width, height))
            out_a = self._save_split_image(left, target_a, cropped)
            out_b = self._save_split_image(right, target_b, cropped)

        try:
            os.remove(target)
        except OSError as detail:
            self.log.log(_("Could not remove combined crop %s: %s") % (target, detail))

        self.log.log(
            _("Cropped and split to %s and %s")
            % (os.path.basename(out_a), os.path.basename(out_b))
        )

class DragManagerBase(object):
    def __init__(self):
        self.render_flag = 0
        self.show_handles = True
        self.state = DRAG_NONE
        self.round_x = None
        self.round_y = None
        self.image = None
        self.w = 0
        self.h = 0
        self.left = self.right = self.top = self.bottom = 0
        self.prev_w = self.prev_h = 0
        self.prev_top = self.prev_bottom = 0
        self.prev_left = self.prev_right = 0
        # Distinct crop extremes saved when leaving images (oldest → newest).
        # Ctrl+Shift+Z walks one step further back each press.
        self._saved_crop_stack = []
        self._crop_baseline = None
        self._crop_reset_depth = 0
        self._crop_reset_applied = None
        # Last split polyline carried into the next image (crop-relative).
        self._saved_split = None
        self.split_mode = False
        self.split_points = [list(p) for p in DEFAULT_SPLIT_POINTS]
        self.split_customized = False
        self.split_drag_index = None
        self.split_drag_all = False
        self.split_points0 = None
        self.split_x0 = None
        self.split_y0 = None
        self.split_hover = False
        self.split_moved = False
        self.split_edge_insert = None
        self._split_handle_radius = 8
        self._split_line_hit = 6
        self._split_click_slop = 4
        # Crop-frame polygon (trapezoid etc.); default is the AABB rectangle.
        self.crop_shape_points = [list(p) for p in DEFAULT_CROP_SHAPE]
        self.crop_shape_customized = False
        self.crop_shape_drag_index = None
        self.crop_shape_x0 = None
        self.crop_shape_y0 = None
        self.crop_shape_hover = False
        self.crop_shape_moved = False
        self.crop_shape_edge_insert = None
        # Session override from the eyedropper; carried across images.
        self.split_fill_color_override = None
        self.picking_fill_color = False
        self._undo_stack = []
        self._redo_stack = []
        self._drag_history_snapshot = None
        self._applying_history = False
        self._history_limit = 50
        # Deskew (ScanTailor-style) preview state.
        self.deskew_mode = False
        self.deskew_angle = 0.0
        self.deskew_auto = True
        self._deskew_geom = None
        self._deskew_drag_start_angle = 0.0
        self._deskew_drag_mouse0 = 0.0

    def _capture_history(self):
        """Snapshot crop, rotation and split state for undo/redo."""
        return (
            self.top, self.left, self.right, self.bottom,
            self.w, self.h,
            self.round_x, self.round_y,
            getattr(self, '_rotation', 1),
            tuple(tuple(p) for p in self.split_points),
            bool(self.split_customized),
            tuple(tuple(p) for p in self.crop_shape_points),
            bool(self.crop_shape_customized),
        )

    def _rebuild_display_image(self):
        """Rebuild display buffers for the current rotation; keep crop intact."""
        if not hasattr(self, '_orig_image') or self._orig_image is None:
            return
        image = self.apply_rotation(self._orig_image)
        self._image = image
        if image.mode == 'P':
            image_rgb = image.copy().convert("RGB")
        else:
            image_rgb = image
        mult = len(image_rgb.mode)
        self.blurred = image_rgb.copy().filter(
            ImageFilter.SMOOTH_MORE).point([x // 2 for x in range(256)] * mult)
        self.xor = image_rgb.copy().point([x ^ 128 for x in range(256)] * mult)

    def _restore_history(self, state):
        if len(state) >= 13:
            (top, left, right, bottom, w, h, round_x, round_y,
             rotation, split_points, split_customized,
             crop_shape_points, crop_shape_customized) = state
        else:
            (top, left, right, bottom, w, h, round_x, round_y,
             rotation, split_points, split_customized) = state
            crop_shape_points = DEFAULT_CROP_SHAPE
            crop_shape_customized = False
        self._applying_history = True
        try:
            self.w, self.h = w, h
            self.round_x, self.round_y = round_x, round_y
            self._rotation = rotation
            self.split_points = [list(p) for p in split_points]
            self.split_customized = split_customized
            self.crop_shape_points = [list(p) for p in crop_shape_points]
            self.crop_shape_customized = crop_shape_customized
            self.top, self.left, self.right, self.bottom = top, left, right, bottom
            self._rebuild_display_image()
            self.image_set()
            self.render()
        finally:
            self._applying_history = False
        self._history_notify()

    def _history_notify(self):
        notify = getattr(self, 'on_history_changed', None)
        if notify is not None:
            notify()

    def clear_history(self):
        self._undo_stack = []
        self._redo_stack = []
        self._drag_history_snapshot = None
        self._history_notify()

    def push_history(self):
        """Push current state before a user-driven change."""
        if self._image is None or self._applying_history:
            return
        self._undo_stack.append(self._capture_history())
        if len(self._undo_stack) > self._history_limit:
            self._undo_stack.pop(0)
        self._redo_stack = []
        self._history_notify()

    def _commit_drag_history(self):
        before = self._drag_history_snapshot
        self._drag_history_snapshot = None
        if before is None or self._image is None or self._applying_history:
            return
        if before == self._capture_history():
            return
        self._undo_stack.append(before)
        if len(self._undo_stack) > self._history_limit:
            self._undo_stack.pop(0)
        self._redo_stack = []
        self._history_notify()

    def can_undo(self):
        return bool(self._undo_stack) and self._image is not None

    def can_redo(self):
        return bool(self._redo_stack) and self._image is not None

    def undo(self, *args):
        if not self.can_undo():
            return False
        self._redo_stack.append(self._capture_history())
        self._restore_history(self._undo_stack.pop())
        return True

    def redo(self, *args):
        if not self.can_redo():
            return False
        self._undo_stack.append(self._capture_history())
        self._restore_history(self._redo_stack.pop())
        return True

    def _reset_split_points(self):
        self.split_points = [list(p) for p in DEFAULT_SPLIT_POINTS]
        self.split_customized = False

    def _mark_split_customized(self):
        self.split_customized = True

    def _reset_crop_shape_points(self):
        self.crop_shape_points = [list(p) for p in DEFAULT_CROP_SHAPE]
        self.crop_shape_customized = False

    def _mark_crop_shape_customized(self):
        self.crop_shape_customized = True

    def crop_shape_is_nonrect(self):
        """True when the crop frame polygon is not the default rectangle."""
        return (
            bool(self.crop_shape_customized)
            or not crop_shape_is_rectangular(self.crop_shape_points)
        )

    def clear_split_fill_override(self):
        self.split_fill_color_override = None
        self.picking_fill_color = False

    def sample_image_color(self, x, y):
        """Return (r, g, b) from the display image at screen coords, or None."""
        if self.image is None:
            return None
        w, h = self.image.size
        px = int(round(x))
        py = int(round(y))
        if px < 0 or py < 0 or px >= w or py >= h:
            return None
        pixel = self.image.getpixel((px, py))
        if isinstance(pixel, int):
            return (pixel, pixel, pixel)
        if isinstance(pixel, (tuple, list)) and len(pixel) >= 3:
            return (int(pixel[0]), int(pixel[1]), int(pixel[2]))
        return None

    def split_reset(self):
        """Restore the default vertical split (no extra vertices)."""
        self.push_history()
        self._reset_split_points()
        self.split_hover = False
        self.render()

    def nudge_split_horizontal(self, delta, record=True):
        """Move the whole split polyline horizontally by a fraction of width."""
        if not self.split_points:
            return False
        xs = [p[0] for p in self.split_points]
        delta = clamp(float(delta), -min(xs), 1.0 - max(xs))
        if abs(delta) < 1e-12:
            return False
        if record:
            self.push_history()
        self.split_points = [
            [xf + delta, yf] for xf, yf in self.split_points]
        self._clamp_split_to_crop_shape()
        self._mark_split_customized()
        self.render()
        return True

    def nudge_crop_edge(self, edge, frac, record=True):
        """Move one crop edge by a fraction of image width/height.

        edge: 'left' or 'bottom'
        frac: signed fraction (e.g. -0.0025 moves left/up)

        Deltas are snapped to the JPEG iMCU grid so a small move toward the
        inside of the crop is not undone by fix() rounding down.
        """
        if self._image is None or self.w <= 0 or self.h <= 0:
            return False

        def _mcu_delta(size, frac, round_u):
            delta = int(round(size * float(frac)))
            ru = max(int(round_u or 1), 1)
            if delta == 0:
                delta = 1 if frac > 0 else -1
            # At least one MCU step in the intended direction.
            mag = max(abs(delta), ru)
            mag = ((mag + ru - 1) // ru) * ru
            return mag if frac > 0 else -mag

        if edge == 'left':
            delta = _mcu_delta(self.w, frac, self.round_x)
            new_left = clamp(self.left + delta, 0, self.right - 1)
            if new_left == self.left:
                return False
            if record:
                self.push_history()
            self.set_crop(self.top, new_left, self.right, self.bottom)
            return True
        if edge == 'bottom':
            # Bottom is only MCU-aligned when round_right_and_bottom is set.
            round_u = self.round_y if self.round_right_and_bottom else 1
            delta = _mcu_delta(self.h, frac, round_u)
            new_bottom = clamp(self.bottom + delta, self.top + 1, self.h)
            if new_bottom == self.bottom:
                return False
            if record:
                self.push_history()
            self.set_crop(self.top, self.left, self.right, new_bottom)
            return True
        return False

    def split_create_vertex_at(self, x, y):
        """Insert a vertex on the split polyline nearest to screen (x, y)."""
        points = self._split_screen_points()
        if len(points) < 2:
            return False
        best = None
        for i in range(len(points) - 1):
            x0, y0 = points[i]
            x1, y1 = points[i + 1]
            dist2, t = self._split_point_to_segment(x, y, x0, y0, x1, y1)
            if best is None or dist2 < best[0]:
                best = (dist2, i, t)
        if best is None:
            return False
        seg_i, t = best[1], best[2]
        # Keep the new point clearly between existing vertices.
        t = clamp(t, 0.05, 0.95)
        x0, y0 = self.split_points[seg_i]
        x1, y1 = self.split_points[seg_i + 1]
        xf = x0 + t * (x1 - x0)
        yf = y0 + t * (y1 - y0)
        self.push_history()
        self.split_points.insert(seg_i + 1, [xf, yf])
        self._mark_split_customized()
        self.render()
        return True

    def crop_shape_reset(self):
        """Restore the default rectangular crop frame (no extra vertices)."""
        self.push_history()
        self._reset_crop_shape_points()
        self.crop_shape_hover = False
        self.render()

    def crop_shape_create_vertex_at(self, x, y):
        """Insert a vertex on the crop-frame polygon nearest to screen (x, y)."""
        points = self._crop_shape_screen_points()
        if len(points) < 2:
            return False
        best = None
        n = len(points)
        for i in range(n):
            x0, y0 = points[i]
            x1, y1 = points[(i + 1) % n]
            dist2, t = self._split_point_to_segment(x, y, x0, y0, x1, y1)
            if best is None or dist2 < best[0]:
                best = (dist2, i, t)
        if best is None:
            return False
        seg_i, t = best[1], best[2]
        t = clamp(t, 0.05, 0.95)
        x0, y0 = self.crop_shape_points[seg_i]
        x1, y1 = self.crop_shape_points[(seg_i + 1) % n]
        xf = x0 + t * (x1 - x0)
        yf = y0 + t * (y1 - y0)
        self.push_history()
        self.crop_shape_points.insert(seg_i + 1, [xf, yf])
        self._mark_crop_shape_customized()
        self._clamp_split_to_crop_shape()
        self.render()
        return True

    def _current_crop_corners(self):
        """Return current crop as (top, left, right, bottom), or None."""
        if self._image is None or self.w <= 0 or self.h <= 0:
            return None
        top, left, right, bottom = (
            int(self.top), int(self.left), int(self.right), int(self.bottom))
        if right <= left or bottom <= top:
            return None
        return (top, left, right, bottom)

    def save_prev_crop(self):
        """Remember the current crop extremes when changing image.

        Only pushes when the rectangle differs from the newest saved one.
        The tip of the stack is also used to carry the crop into the next image.
        Also remembers the split polyline (crop-relative) for the next image.
        """
        if self.split_points and len(self.split_points) >= 2:
            self._saved_split = (
                [list(p) for p in self.split_points],
                bool(self.split_customized),
            )
        corners = self._current_crop_corners()
        if corners is None:
            return False
        stack = self._saved_crop_stack
        if not stack or stack[-1] != corners:
            stack.append(corners)
            limit = getattr(self, '_history_limit', 50)
            while len(stack) > limit:
                stack.pop(0)
        self._crop_reset_depth = 0
        self._crop_reset_applied = None
        # Keep legacy fields in sync for any older call sites.
        top, left, right, bottom = corners
        self.prev_w = self.w
        self.prev_h = self.h
        self.prev_top = top
        self.prev_left = left
        self.prev_right = right
        self.prev_bottom = bottom
        self._history_notify()
        return True

    def _restore_saved_split(self):
        """Apply the split remembered for the next image (after crop restore)."""
        saved = getattr(self, '_saved_split', None)
        if not saved:
            return False
        pts, customized = saved
        if not pts or len(pts) < 2:
            return False
        self.split_points = [
            [clamp(float(x), 0.0, 1.0), clamp(float(y), 0.0, 1.0)]
            for x, y in pts
        ]
        if len(self.split_points) < 2:
            self._reset_split_points()
            return False
        self.split_customized = bool(customized)
        self._clamp_split_to_crop_shape()
        return True

    def set_crop_baseline(self):
        """Record the crop applied when this image was opened (before edits)."""
        self._crop_baseline = self._current_crop_corners()
        self._history_notify()

    def crop_matches_baseline(self):
        """True if the crop was not changed since this image was opened."""
        base = getattr(self, '_crop_baseline', None)
        if base is None:
            return True
        return self._current_crop_corners() == base

    def _apply_crop_corners(self, corners):
        """Apply (top, left, right, bottom), clamped to this image size."""
        if corners is None or len(corners) != 4:
            return False
        if self._image is None or self.w <= 0 or self.h <= 0:
            return False
        top, left, right, bottom = corners
        left = max(0, min(int(left), max(self.w - 1, 0)))
        right = max(left + 1, min(int(right), self.w))
        top = max(0, min(int(top), max(self.h - 1, 0)))
        bottom = max(top + 1, min(int(bottom), self.h))
        if right <= left or bottom <= top:
            return False
        self.set_crop(top, left, right, bottom)
        return True

    def restore_prev_crop(self):
        """Apply the newest saved crop, clamped to this image size."""
        stack = getattr(self, '_saved_crop_stack', None) or []
        if not stack:
            # Still carry split even when there is no prior crop rectangle.
            self._restore_saved_split()
            return False
        if not self._apply_crop_corners(stack[-1]):
            self._restore_saved_split()
            return False
        # Carried tip counts as depth 1 so the first Reset goes older.
        self._crop_reset_depth = 1
        self._crop_reset_applied = self._current_crop_corners()
        # Re-apply crop-relative split after set_crop (set_image had reset it).
        self._restore_saved_split()
        return True

    def _crop_stack_depth(self):
        """How far back the current crop is in the saved stack (0 = not in it).

        1 = newest tip, 2 = one older, etc. Uses the last Reset walk position
        when clamping made the live crop differ from the stored corners.
        """
        stack = getattr(self, '_saved_crop_stack', None) or []
        current = self._current_crop_corners()
        if not stack or current is None:
            return 0
        for i in range(len(stack) - 1, -1, -1):
            if stack[i] == current:
                return len(stack) - i
        depth = getattr(self, '_crop_reset_depth', 0)
        applied = getattr(self, '_crop_reset_applied', None)
        if depth > 0 and depth <= len(stack) and applied is not None and current == applied:
            return depth
        return 0

    def _next_prev_image_crop_corners(self):
        """Next older crop corners for Reset / Ctrl+Shift+Z, or None."""
        stack = getattr(self, '_saved_crop_stack', None) or []
        if not stack or self._image is None:
            return None
        next_depth = self._crop_stack_depth() + 1
        if next_depth > len(stack):
            return None
        return stack[-next_depth]

    def can_restore_prev_image_crop(self):
        """True when Reset crop area can walk one step further back."""
        return self._next_prev_image_crop_corners() is not None

    def restore_prev_image_crop(self, record=True):
        """Walk one step further back through distinct saved crop regions."""
        if self._image is None:
            return False
        stack = getattr(self, '_saved_crop_stack', None) or []
        next_depth = self._crop_stack_depth() + 1
        if not stack or next_depth > len(stack):
            return False
        corners = stack[-next_depth]
        if record:
            self.push_history()
        if not self._apply_crop_corners(corners):
            if record and self._undo_stack:
                self._undo_stack.pop()
                self._history_notify()
            return False
        self._crop_reset_depth = next_depth
        self._crop_reset_applied = self._current_crop_corners()
        self._history_notify()
        return True

    def set_image(self, image):
        keep_history = getattr(self, '_keep_history_on_set_image', False)
        if image is None:
            if hasattr(self, 'blurred'): del self.blurred
            if hasattr(self, 'xor'): del self.xor
            self.left = self.right = self.top = self.bottom = 0
            self.w = self.h = 0
            self._image = None
            self._reset_split_points()
            self._reset_crop_shape_points()
            self.picking_fill_color = False
            if not keep_history:
                self.clear_history()
        else:
            self._orig_image = image.copy()
            self._rotation = 1
            # New image: start from defaults; restore_prev_crop() re-applies the
            # remembered split. Keep current split/shape on zoom/deskew rebuilds.
            if not keep_history:
                self._reset_split_points()
                self._reset_crop_shape_points()
                self.clear_history()
            self.picking_fill_color = False
            self.image_or_rotation_changed()

    def apply_rotation(self, image):
        if self.rotation == 1: return image.copy()
        if self.rotation == 3: return image.transpose(Image.ROTATE_180)
        if self.rotation == 6: return image.transpose(Image.ROTATE_270)
        if self.rotation == 8: return image.transpose(Image.ROTATE_90)

    def image_or_rotation_changed(self):
        self._image = image = self.apply_rotation(self._orig_image)
        # Always start from a full-frame crop. The remembered rectangle from
        # the previous image is applied via restore_prev_crop(); further
        # history is available with Reset crop area (Ctrl+Shift+Z).
        self.top, self.bottom = self.fix(
            0, self.h, self.h, self.round_y, self.rotation in (3, 8))
        self.left, self.right = self.fix(
            0, self.w, self.w, self.round_x, self.rotation in (3, 6))
        if image.mode == 'P':
            image_rgb = image.copy().convert("RGB")
        else:
            image_rgb = image
        mult = len(image_rgb.mode) # replicate filter for L, RGB, RGBA
        self.blurred = image_rgb.copy().filter(
            ImageFilter.SMOOTH_MORE).point([x//2 for x in range(256)] * mult)
        self.xor = image_rgb.copy().point([x ^ 128 for x in range(256)] * mult)
        self.image_set()
        self.render()

    # Note that if the image is rotated so that (for the axis fix() is 
    # examining) the original right or bottom is now at the top or left,
    # AND the image size is not a multiple of the iMCU for that axis,  
    # the code below "autocrops" the image to the iMCU boundary nearest the
    # top or left (as the case may be).
    def fix(self, a, b, lim, r, reverse):
        """
        a, b: interval to fix
        lim: upper bound
        r: rounding size
        reverse: True to treat the upper bound as the origin
        """
        a, b = sorted((int(a), int(b)))
        r = max(int(r), 1)
        lim = max(int(lim), 0)
        if reverse:
            a = lim - ((((lim - a) + r - 1) // r) * r)
            # Rotation of non-ICU-aligned images can push bounds outside
            # the visible area, and while it might be nice to be able to
            # expose this, I don't know how to; so, crop inwards instead.
            if a < 0:
                a += r
        else:
            a = (a // r) * r

        # A command line option specifies whether the left and bottom edges
        # of the picture should also be aligned on iMCU boundaries.
        # Note that if the image has been rotated the first pixel on this
        # axis may be in an incomplete iMCU block; deal with this.
        if self.round_right_and_bottom:
                b = (b - a) // r * r + a

        # Never leave the image: keep 0 <= a < b <= lim when possible.
        a = clamp(a, 0, lim)
        b = clamp(b, 0, lim)
        if lim > 0 and b <= a:
            if a >= lim:
                a = max(0, lim - r)
                b = lim
            else:
                b = min(lim, a + r)
        return a, b

    def get_corners(self):
        return self.top, self.left, self.right, self.bottom

    def get_screencorners(self):
        t, l, r, b = self.get_corners()
        s = max(float(self.scale), 1e-9)
        t, l, r, b = int(t / s), int(l / s), int(r / s), int(b / s)
        if self.image is not None:
            iw, ih = self.image.size
            t = clamp(t, 0, ih)
            l = clamp(l, 0, iw)
            r = clamp(r, 0, iw)
            b = clamp(b, 0, ih)
            if r <= l and iw > 0:
                r = min(iw, l + 1)
            if b <= t and ih > 0:
                b = min(ih, t + 1)
        return t, l, r, b

    def describe_ratio(self):
        w = self.right - self.left
        h = self.bottom - self.top
        return describe_ratio(w, h)

    def set_stdsize(self, x, y):
        # if frame doesn't fit in image, scale, preserving aspect ratio
        if (x > self.w):
            y = y * self.w / x
            x = self.w
        if (y > self.h):
            x = x * self.h / y
            y = self.h

        # calculate new crop area, preserving center
        left = (self.left + self.right - x) / 2
        right = left + x
        top = (self.top + self.bottom - y) / 2
        bottom = top + y

        # move crop area into the image, if necessary
        if (left < 0):
            left = 0
            right = x
        if (right > self.w):
            right = self.w
            left = right - x
        if (top < 0):
            top = 0
            bottom = y
        if (bottom > self.h):
            bottom = self.h
            top = bottom - y

        self.set_crop (top, left, right, bottom)

    def set_crop(self, top, left, right, bottom):
        old_t, old_l = getattr(self, 'top', 0), getattr(self, 'left', 0)
        old_r, old_b = getattr(self, 'right', 0), getattr(self, 'bottom', 0)
        old_w = old_r - old_l
        old_h = old_b - old_t
        # Keep user-edited split vertices fixed in image space while the
        # crop moves/resizes. Untouched default split stays crop-relative.
        abs_pts = None
        if self.split_customized and old_w > 0 and old_h > 0 and self.split_points:
            abs_pts = [
                (old_l + float(xf) * old_w, old_t + float(yf) * old_h)
                for xf, yf in self.split_points
            ]
        # Same for a non-rectangular crop frame polygon.
        abs_shape = None
        if (self.crop_shape_customized and old_w > 0 and old_h > 0
                and self.crop_shape_points):
            abs_shape = [
                (old_l + float(xf) * old_w, old_t + float(yf) * old_h)
                for xf, yf in self.crop_shape_points
            ]

        self.top, self.bottom = self.fix(top, bottom, self.h, self.round_y, self.rotation in (3, 8))
        self.left, self.right = self.fix(left, right, self.w, self.round_x, self.rotation in (3, 6))
        # Belt-and-suspenders: crop must stay inside the image.
        self.top = clamp(self.top, 0, max(self.h - 1, 0))
        self.left = clamp(self.left, 0, max(self.w - 1, 0))
        self.bottom = clamp(self.bottom, min(self.top + 1, self.h), self.h)
        self.right = clamp(self.right, min(self.left + 1, self.w), self.w)

        if abs_pts is not None:
            new_w = float(max(self.right - self.left, 1))
            new_h = float(max(self.bottom - self.top, 1))
            self.split_points = [
                [clamp((ax - self.left) / new_w, 0.0, 1.0),
                 clamp((ay - self.top) / new_h, 0.0, 1.0)]
                for ax, ay in abs_pts
            ]
            self._pin_split_endpoints()
        if abs_shape is not None:
            new_w = float(max(self.right - self.left, 1))
            new_h = float(max(self.bottom - self.top, 1))
            self.crop_shape_points = [
                [clamp((ax - self.left) / new_w, 0.0, 1.0),
                 clamp((ay - self.top) / new_h, 0.0, 1.0)]
                for ax, ay in abs_shape
            ]
        # Whatever the AABB/shape did, keep the split inside the frame.
        self._clamp_split_to_crop_shape()
        self.render()

    def _crop_shape_y_bounds_at(self, xf):
        """Return (y_top, y_bottom) of the crop-frame polygon at crop-relative x.

        Used so the split line stays inside the frame and spans its height at
        that x (rectangle → 0..1; trapezoid → the local top/bottom edges).
        """
        xf = clamp(float(xf), 0.0, 1.0)
        pts = self.crop_shape_points or list(DEFAULT_CROP_SHAPE)
        if len(pts) < 2:
            return 0.0, 1.0
        ys = []
        n = len(pts)
        for i in range(n):
            x0, y0 = float(pts[i][0]), float(pts[i][1])
            x1, y1 = float(pts[(i + 1) % n][0]), float(pts[(i + 1) % n][1])
            if abs(x1 - x0) < 1e-12:
                if abs(x0 - xf) <= 1e-9:
                    ys.append(y0)
                    ys.append(y1)
                continue
            lo, hi = (x0, x1) if x0 <= x1 else (x1, x0)
            if xf < lo - 1e-12 or xf > hi + 1e-12:
                continue
            t = (xf - x0) / (x1 - x0)
            ys.append(y0 + t * (y1 - y0))
        if not ys:
            return 0.0, 1.0
        y_lo = clamp(min(ys), 0.0, 1.0)
        y_hi = clamp(max(ys), 0.0, 1.0)
        if y_hi < y_lo:
            y_lo, y_hi = y_hi, y_lo
        if y_hi - y_lo < 1e-9:
            # Degenerate slice: fall back to full frame height.
            return 0.0, 1.0
        return y_lo, y_hi

    def _clamp_split_to_crop_shape(self):
        """Keep every split vertex inside the crop frame; pin ends to its height."""
        if len(self.split_points) < 2:
            return
        n = len(self.split_points)
        for i, (xf, yf) in enumerate(self.split_points):
            xf = clamp(float(xf), 0.0, 1.0)
            y_lo, y_hi = self._crop_shape_y_bounds_at(xf)
            if i == 0:
                yf = y_lo
            elif i == n - 1:
                yf = y_hi
            else:
                yf = clamp(float(yf), y_lo, y_hi)
            self.split_points[i] = [xf, yf]

    def _pin_split_endpoints(self):
        """Keep the first/last split vertices on the frame top/bottom at their x."""
        self._clamp_split_to_crop_shape()

    def _screen_to_image_xy(self, x, y):
        """Map display (screen) coords to full-image pixel coords."""
        s = float(self.scale)
        return (float(x) * s, float(y) * s)

    def _expand_or_move_aabb_for_point(self, abs_x, abs_y, x0_frac, y0_frac):
        """Grow/move the crop AABB so it includes (abs_x, abs_y).

        Vertices that started on an AABB edge drag that edge with them
        (so pulling the top/bottom horizontal of the marco expands or
        shrinks the frame). Returns True if the AABB changed.
        """
        abs_x = clamp(float(abs_x), 0.0, float(self.w))
        abs_y = clamp(float(abs_y), 0.0, float(self.h))
        new_t = float(self.top)
        new_l = float(self.left)
        new_r = float(self.right)
        new_b = float(self.bottom)
        # Pull the edge we started on, or expand past any edge.
        if y0_frac <= 1e-6 or abs_y < new_t:
            new_t = abs_y
        if y0_frac >= 1.0 - 1e-6 or abs_y > new_b:
            new_b = abs_y
        if x0_frac <= 1e-6 or abs_x < new_l:
            new_l = abs_x
        if x0_frac >= 1.0 - 1e-6 or abs_x > new_r:
            new_r = abs_x
        # Keep a usable rectangle inside the image.
        min_w = max(int(self.round_x or 1), 1)
        min_h = max(int(self.round_y or 1), 1)
        if new_b < new_t + min_h:
            if y0_frac <= 1e-6:
                new_t = max(0.0, new_b - min_h)
            else:
                new_b = min(float(self.h), new_t + min_h)
        if new_r < new_l + min_w:
            if x0_frac <= 1e-6:
                new_l = max(0.0, new_r - min_w)
            else:
                new_r = min(float(self.w), new_l + min_w)
        new_t = clamp(new_t, 0.0, float(self.h))
        new_b = clamp(new_b, 0.0, float(self.h))
        new_l = clamp(new_l, 0.0, float(self.w))
        new_r = clamp(new_r, 0.0, float(self.w))
        if (int(round(new_t)) == self.top and int(round(new_l)) == self.left
                and int(round(new_r)) == self.right
                and int(round(new_b)) == self.bottom):
            return False
        self.set_crop(new_t, new_l, new_r, new_b)
        return True

    def _place_shape_vertex_at_image(self, idx, abs_x, abs_y, x0_frac, y0_frac):
        """Move crop-frame vertex idx to image coords, expanding the marco if needed."""
        abs_x = clamp(float(abs_x), 0.0, float(self.w))
        abs_y = clamp(float(abs_y), 0.0, float(self.h))
        outside = (
            abs_x < self.left or abs_x > self.right
            or abs_y < self.top or abs_y > self.bottom)
        on_edge = (
            x0_frac <= 1e-6 or x0_frac >= 1.0 - 1e-6
            or y0_frac <= 1e-6 or y0_frac >= 1.0 - 1e-6)
        # Default rectangle handles: just resize the AABB (unit square stays).
        if (not self.crop_shape_customized and on_edge
                and len(self.crop_shape_points) == 4
                and crop_shape_is_rectangular(self.crop_shape_points)):
            self._expand_or_move_aabb_for_point(abs_x, abs_y, x0_frac, y0_frac)
            self._clamp_split_to_crop_shape()
            return
        if outside or on_edge:
            self._expand_or_move_aabb_for_point(abs_x, abs_y, x0_frac, y0_frac)
        w = float(max(self.right - self.left, 1))
        h = float(max(self.bottom - self.top, 1))
        self.crop_shape_points[idx] = [
            clamp((abs_x - self.left) / w, 0.0, 1.0),
            clamp((abs_y - self.top) / h, 0.0, 1.0),
        ]
        if not crop_shape_is_rectangular(self.crop_shape_points):
            self._mark_crop_shape_customized()
        self._clamp_split_to_crop_shape()

    def _place_split_vertex_at_image(self, idx, abs_x, abs_y):
        """Move a split vertex; expand the marco when dragged outside."""
        abs_x = clamp(float(abs_x), 0.0, float(self.w))
        abs_y = clamp(float(abs_y), 0.0, float(self.h))
        n = len(self.split_points)
        # Only grow the frame when the pointer leaves it (sideways drag of an
        # endpoint must not nudge the top/bottom edge).
        if abs_y < self.top:
            if self.split_customized or len(self.split_points) > 2:
                self._mark_split_customized()
            self._expand_or_move_aabb_for_point(abs_x, abs_y, 0.5, 0.0)
        elif abs_y > self.bottom:
            if self.split_customized or len(self.split_points) > 2:
                self._mark_split_customized()
            self._expand_or_move_aabb_for_point(abs_x, abs_y, 0.5, 1.0)
        elif abs_x < self.left:
            if self.split_customized or len(self.split_points) > 2:
                self._mark_split_customized()
            self._expand_or_move_aabb_for_point(
                abs_x, clamp(abs_y, self.top, self.bottom), 0.0, 0.5)
        elif abs_x > self.right:
            if self.split_customized or len(self.split_points) > 2:
                self._mark_split_customized()
            self._expand_or_move_aabb_for_point(
                abs_x, clamp(abs_y, self.top, self.bottom), 1.0, 0.5)
        w = float(max(self.right - self.left, 1))
        h = float(max(self.bottom - self.top, 1))
        new_x = clamp((abs_x - self.left) / w, 0.0, 1.0)
        y_lo, y_hi = self._crop_shape_y_bounds_at(new_x)
        if idx == 0:
            new_y = y_lo
        elif idx == n - 1:
            new_y = y_hi
        else:
            new_y = clamp((abs_y - self.top) / h, y_lo, y_hi)
        self.split_points[idx] = [new_x, new_y]

    def get_image(self):
        return self._image
    image = property(get_image, set_image, None,
                "change the target of this DragManager")

    def _guide_rgb(self):
        """Resolve crop/split overlay colour from App settings when available."""
        g = getattr(self, 'g', None)
        settings = getattr(g, 'settings', None) if g is not None else None
        default = DEFAULT_SETTINGS["guide_color"]
        if settings is not None:
            return parse_hex_color(settings.get("guide_color", default))
        return parse_hex_color(default)

    def rendered(self):
        if self.image is None: return None
        if getattr(self, 'deskew_mode', False):
            return self._rendered_deskew()

        t, l, r, b = self.get_screencorners()

        assert isinstance(t, int), t
        assert isinstance(l, int), l
        assert isinstance(r, int), r
        assert isinstance(b, int), b

        shape_pts = self._crop_shape_screen_points()
        mask = Image.new('1', self.image.size, 0)
        if len(shape_pts) >= 3 and self.crop_shape_is_nonrect():
            ImageDraw.Draw(mask).polygon(shape_pts, fill=1)
        else:
            mask.paste(1, (l, t, r, b))
        image = Image.composite(self.image, self.blurred, mask)

        if self.show_handles:
            dx = (r - l) / 3
            dy = (b - t) / 3

            # Rule-of-thirds guides: XOR so they stay visible on any image.
            mask = Image.new('1', self.image.size, 1)
            draw = ImageDraw.Draw(mask)
            draw.line([l, t+dy, r, t+dy], fill=0)
            draw.line([l, b-dy, r, b-dy], fill=0)
            draw.line([l+dx, t, l+dx, b], fill=0)
            draw.line([r-dx, t, r-dx, b], fill=0)
            image = Image.composite(image, self.xor, mask)

        # Draw coloured guides in RGB so grayscale sources still show the
        # Settings colour (L-mode line fills were a near-white gray).
        need_guides = self.show_handles or self.split_mode
        if need_guides and image.mode not in ('RGB', 'RGBA'):
            image = image.convert('RGB')

        if self.show_handles:
            # Outer crop border (polygon when middle points / trapezoid).
            draw = ImageDraw.Draw(image)
            active = self.crop_shape_hover or self.state == DRAG_CROP_SHAPE
            if active:
                rgb = (0, 200, 0)
            else:
                rgb = self._guide_rgb()
            color = color_for_image_mode(rgb, image.mode)
            stroke = 3 if active else 2
            if len(shape_pts) >= 2:
                ring = list(shape_pts) + [shape_pts[0]]
                draw.line(ring, fill=color, width=stroke)
            # Handles on every frame vertex (corners + middle points).
            rad = self._split_handle_radius
            for cx, cy in shape_pts:
                draw.ellipse(
                    [cx - rad, cy - rad, cx + rad, cy + rad],
                    fill=color, outline=color)

        if self.split_mode:
            points = self._split_screen_points()
            draw = ImageDraw.Draw(image)
            active = self.split_hover or self.state == DRAG_SPLIT
            if active:
                rgb = (0, 200, 0)
            else:
                rgb = self._guide_rgb()
            color = color_for_image_mode(rgb, image.mode)
            width = 3 if active else 2
            if len(points) >= 2:
                draw.line(points, fill=color, width=width)
            rad = self._split_handle_radius
            for cx, cy in points:
                draw.ellipse(
                    [cx - rad, cy - rad, cx + rad, cy + rad],
                    fill=color, outline=color)
        return image

    def _rendered_deskew(self):
        """Preview: rotate image under a fixed alignment grid and circle."""
        base = self.image.convert('RGB')
        angle = float(getattr(self, 'deskew_angle', 0.0) or 0.0)
        bg = (55, 55, 55)
        rotated = base.rotate(
            angle, resample=Image.BICUBIC, expand=True, fillcolor=bg)
        rw, rh = rotated.size
        # Circle must fit inside the canvas so the blue handles stay visible.
        radius = int(0.5 * math.hypot(rw, rh)) + 16
        pad = max(56, int(0.1 * max(rw, rh)), radius - rw // 2 + 20,
                  radius - rh // 2 + 20)
        cw, ch = rw + 2 * pad, rh + 2 * pad
        canvas = Image.new('RGB', (cw, ch), bg)
        ox = (cw - rw) // 2
        oy = (ch - rh) // 2
        canvas.paste(rotated, (ox, oy))
        cx, cy = cw // 2, ch // 2
        handle_r = max(9, min(cw, ch) // 80)
        self._deskew_geom = {
            'cw': cw, 'ch': ch, 'ox': ox, 'oy': oy,
            'rw': rw, 'rh': rh, 'cx': cx, 'cy': cy, 'radius': radius,
            'handle_r': handle_r,
        }
        draw = ImageDraw.Draw(canvas)
        grid = (70, 130, 210)
        step = max(16, min(cw, ch) // 28)
        for x in range(0, cw, step):
            draw.line([(x, 0), (x, ch - 1)], fill=grid)
        for y in range(0, ch, step):
            draw.line([(0, y), (cw - 1, y)], fill=grid)
        axis = (50, 160, 255)
        draw.line([(cx, 0), (cx, ch - 1)], fill=axis, width=2)
        draw.line([(0, cy), (cw - 1, cy)], fill=axis, width=1)
        draw.ellipse(
            [cx - radius, cy - radius, cx + radius, cy + radius],
            outline=axis, width=2)
        # Blue drag points around the circle (ScanTailor-style handles).
        handle_fill = (40, 140, 255)
        handle_edge = (220, 240, 255)
        hr = handle_r
        for hx, hy in self._deskew_handle_positions():
            draw.ellipse(
                [hx - hr - 1, hy - hr - 1, hx + hr + 1, hy + hr + 1],
                fill=handle_edge)
            draw.ellipse(
                [hx - hr, hy - hr, hx + hr, hy + hr],
                fill=handle_fill, outline=(255, 255, 255))
        return canvas

    def _deskew_handle_positions(self):
        """Blue handle centres on the deskew circle (N/E/S/W + diagonals)."""
        g = getattr(self, '_deskew_geom', None)
        if not g:
            return []
        cx, cy, rad = g['cx'], g['cy'], g['radius']
        pts = []
        # Eight points evenly around the circle for easy grabbing.
        for deg in (0, 45, 90, 135, 180, 225, 270, 315):
            rad_a = math.radians(deg)
            pts.append((
                int(round(cx + rad * math.cos(rad_a))),
                int(round(cy - rad * math.sin(rad_a))),
            ))
        return pts

    def _deskew_hit_handle(self, x, y):
        g = getattr(self, '_deskew_geom', None)
        if not g:
            return False
        hr = g.get('handle_r', 9) + 10
        hr2 = hr * hr
        for hx, hy in self._deskew_handle_positions():
            if (x - hx) ** 2 + (y - hy) ** 2 <= hr2:
                return True
        # Also allow dragging near the circle rim between handles.
        cx, cy, rad = g['cx'], g['cy'], g['radius']
        dist = math.hypot(x - cx, y - cy)
        return abs(dist - rad) <= 16

    def _deskew_mouse_angle(self, x, y):
        g = getattr(self, '_deskew_geom', None)
        if not g:
            return 0.0
        return math.degrees(math.atan2(-(y - g['cy']), x - g['cx']))

    def set_deskew_angle(self, angle, render=True):
        self.deskew_angle = clamp(float(angle), -45.0, 45.0)
        if render:
            self.render()

    def _split_screen_points(self):
        """Return split vertices in display coordinates, top to bottom.

        Endpoints follow the crop-frame top/bottom at each x so the line
        never leaves the marco (including trapezoid frames).
        """
        t, l, r, b = self.get_screencorners()
        w = max(r - l, 1)
        h = max(b - t, 1)
        n = len(self.split_points)
        out = []
        for i, (xf, yf) in enumerate(self.split_points):
            xf = clamp(float(xf), 0.0, 1.0)
            y_lo, y_hi = self._crop_shape_y_bounds_at(xf)
            if i == 0:
                yf = y_lo
            elif i == n - 1:
                yf = y_hi
            else:
                yf = clamp(float(yf), y_lo, y_hi)
            out.append(
                (l + int(round(w * xf)),
                 t + int(round(h * yf))))
        return out

    def _crop_shape_screen_points(self):
        """Return crop-frame polygon vertices in display coordinates."""
        t, l, r, b = self.get_screencorners()
        w = max(r - l, 1)
        h = max(b - t, 1)
        pts = self.crop_shape_points or DEFAULT_CROP_SHAPE
        return [
            (l + int(round(w * clamp(float(xf), 0.0, 1.0))),
             t + int(round(h * clamp(float(yf), 0.0, 1.0))))
            for xf, yf in pts
        ]

    def _split_point_to_segment(self, px, py, x0, y0, x1, y1):
        """Return (distance_sq, t) for closest point on segment to (px, py)."""
        dx = x1 - x0
        dy = y1 - y0
        if dx == 0 and dy == 0:
            return (px - x0) ** 2 + (py - y0) ** 2, 0.0
        t = ((px - x0) * dx + (py - y0) * dy) / float(dx * dx + dy * dy)
        t = clamp(t, 0.0, 1.0)
        qx = x0 + t * dx
        qy = y0 + t * dy
        return (px - qx) ** 2 + (py - qy) ** 2, t

    def _hit_split(self, x, y):
        """Return ('vertex', i) or ('edge', i, t) or None."""
        points = self._split_screen_points()
        if not points:
            return None
        rad2 = (self._split_handle_radius + 4) ** 2
        for i, (px, py) in enumerate(points):
            if (x - px) ** 2 + (y - py) ** 2 <= rad2:
                return ('vertex', i)
        line2 = self._split_line_hit ** 2
        best = None
        for i in range(len(points) - 1):
            x0, y0 = points[i]
            x1, y1 = points[i + 1]
            dist2, t = self._split_point_to_segment(x, y, x0, y0, x1, y1)
            # Ignore hits too close to existing vertices (already handled).
            if t < 0.05 or t > 0.95:
                continue
            if dist2 <= line2 and (best is None or dist2 < best[0]):
                best = (dist2, i, t)
        if best is None:
            return None
        return ('edge', best[1], best[2])

    def _hit_crop_shape(self, x, y):
        """Return ('vertex', i) or ('edge', i, t) or None for the crop frame."""
        points = self._crop_shape_screen_points()
        if not points:
            return None
        rad2 = (self._split_handle_radius + 4) ** 2
        for i, (px, py) in enumerate(points):
            if (x - px) ** 2 + (y - py) ** 2 <= rad2:
                return ('vertex', i)
        line2 = self._split_line_hit ** 2
        best = None
        n = len(points)
        for i in range(n):
            x0, y0 = points[i]
            x1, y1 = points[(i + 1) % n]
            dist2, t = self._split_point_to_segment(x, y, x0, y0, x1, y1)
            if t < 0.05 or t > 0.95:
                continue
            if dist2 <= line2 and (best is None or dist2 < best[0]):
                best = (dist2, i, t)
        if best is None:
            return None
        return ('edge', best[1], best[2])

    def update_split_hover(self, x, y):
        """Highlight the split line while the pointer is over it."""
        hover = bool(self.split_mode and self._hit_split(x, y) is not None)
        if hover == self.split_hover:
            return hover
        self.split_hover = hover
        self.render()
        return hover

    def update_crop_shape_hover(self, x, y):
        """Highlight the crop frame while the pointer is over a vertex/edge."""
        if getattr(self, 'deskew_mode', False):
            hover = False
        else:
            hover = self._hit_crop_shape(x, y) is not None
        if hover == self.crop_shape_hover:
            return hover
        self.crop_shape_hover = hover
        self.render()
        return hover

    def _classify_resize_only(self, x, y):
        """AABB resize zone under (x, y), ignoring split/shape handles."""
        t, l, r, b = self.get_screencorners()
        dx = (r - l) / 4
        dy = (b - t) / 4

        if x < l: return DRAG_NONE
        if x > r: return DRAG_NONE
        if y < t: return DRAG_NONE
        if y > b: return DRAG_NONE

        if x < l + dx:
            if y < t + dy: return DRAG_TL
            if y < b - dy: return DRAG_L
            return DRAG_BL
        if x < r - dx:
            if y < t + dy: return DRAG_T
            if y < b - dy: return DRAG_C
            return DRAG_B
        if y < t + dy: return DRAG_TR
        if y < b - dy: return DRAG_R
        return DRAG_BR

    def classify(self, x, y):
        if getattr(self, 'deskew_mode', False):
            if self._deskew_hit_handle(x, y):
                return DRAG_DESKEW
            return DRAG_NONE

        if self.split_mode and self._hit_split(x, y) is not None:
            return DRAG_SPLIT

        if self._hit_crop_shape(x, y) is not None:
            return DRAG_CROP_SHAPE

        return self._classify_resize_only(x, y)

    cursor_map = {
        DRAG_TL: 'top_left_corner',
        DRAG_L: 'left_side',
        DRAG_BL: 'bottom_left_corner',
        DRAG_TR: 'top_right_corner',
        DRAG_R: 'right_side',
        DRAG_BR: 'bottom_right_corner',
        DRAG_T: 'top_side',
        DRAG_B: 'bottom_side',
        DRAG_C: 'fleur',
        DRAG_SPLIT: 'sb_h_double_arrow',
        DRAG_DESKEW: 'exchange',
        DRAG_CROP_SHAPE: 'hand1',
    }

    def drag_start(self, x, y, fixed=False):
        self._drag_history_snapshot = self._capture_history()
        self.x0 = x
        self.y0 = y
        self.t0 = self.top
        self.l0 = self.left
        self.r0 = self.right
        self.b0 = self.bottom
        self.split_drag_index = None
        self.split_drag_all = False
        self.split_points0 = None
        self.split_x0 = None
        self.split_y0 = None
        self.split_moved = False
        self.split_edge_insert = None
        self.crop_shape_drag_index = None
        self.crop_shape_x0 = None
        self.crop_shape_y0 = None
        self.crop_shape_moved = False
        self.crop_shape_edge_insert = None

        if getattr(self, 'deskew_mode', False):
            if self._deskew_hit_handle(x, y):
                self.state = DRAG_DESKEW
                self._deskew_drag_mouse0 = self._deskew_mouse_angle(x, y)
                self._deskew_drag_start_angle = float(self.deskew_angle)
                self.deskew_auto = False
                notify = getattr(self, 'on_deskew_manual', None)
                if notify is not None:
                    notify()
            else:
                self.state = DRAG_NONE
            return

        if self.split_mode:
            hit = self._hit_split(x, y)
            if hit is not None:
                if hit[0] == 'vertex':
                    self.split_drag_index = hit[1]
                    self.split_x0 = self.split_points[self.split_drag_index][0]
                    self.split_y0 = self.split_points[self.split_drag_index][1]
                else:
                    # Edge: drag moves the line; click (no move) inserts a vertex.
                    seg_i, t = hit[1], hit[2]
                    x0, y0 = self.split_points[seg_i]
                    x1, y1 = self.split_points[seg_i + 1]
                    xf = x0 + t * (x1 - x0)
                    yf = y0 + t * (y1 - y0)
                    self.split_drag_all = True
                    self.split_points0 = [list(p) for p in self.split_points]
                    self.split_edge_insert = (seg_i + 1, xf, yf)
                    if fixed:
                        # Shift+click inserts immediately and drags the new point.
                        self.split_points.insert(seg_i + 1, [xf, yf])
                        self.split_drag_index = seg_i + 1
                        self.split_drag_all = False
                        self.split_points0 = None
                        self.split_edge_insert = None
                        self.split_x0 = xf
                        self.split_y0 = yf
                        self.split_moved = True
                        self._mark_split_customized()
                        self.render()
                self.split_hover = True
                self.state = DRAG_SPLIT
                self.fixed_ratio = False
                return

        shape_hit = self._hit_crop_shape(x, y)
        if shape_hit is not None:
            n = len(self.crop_shape_points)
            # Vertex handles always edit the frame polygon (move up/down/sideways
            # for trapezoids). AABB resize is via edge-drag away from handles.
            if shape_hit[0] == 'vertex':
                self.crop_shape_drag_index = shape_hit[1]
                self.crop_shape_x0 = self.crop_shape_points[
                    self.crop_shape_drag_index][0]
                self.crop_shape_y0 = self.crop_shape_points[
                    self.crop_shape_drag_index][1]
            else:
                # Edge: click inserts a vertex; Shift+click inserts and drags.
                seg_i, t = shape_hit[1], shape_hit[2]
                x0, y0 = self.crop_shape_points[seg_i]
                x1, y1 = self.crop_shape_points[(seg_i + 1) % n]
                xf = x0 + t * (x1 - x0)
                yf = y0 + t * (y1 - y0)
                insert_at = seg_i + 1
                self.crop_shape_edge_insert = (insert_at, xf, yf)
                if fixed:
                    self.crop_shape_points.insert(insert_at, [xf, yf])
                    self.crop_shape_drag_index = insert_at
                    self.crop_shape_edge_insert = None
                    self.crop_shape_x0 = xf
                    self.crop_shape_y0 = yf
                    self.crop_shape_moved = True
                    self._mark_crop_shape_customized()
                    self.render()
            self.crop_shape_hover = True
            self.state = DRAG_CROP_SHAPE
            self.fixed_ratio = False
            return

        self.state = self.classify(x, y)
        if self.state in (DRAG_TL, DRAG_TR, DRAG_BL, DRAG_BR):
            self.fixed_ratio = fixed
        else:
            # can't drag an edge and preserve ratio (what does that mean?)
            # dragging center always preserves ratio
            self.fixed_ratio = False

    def drag_continue(self, x, y):
        if self.state == DRAG_DESKEW:
            mouse = self._deskew_mouse_angle(x, y)
            delta = mouse - self._deskew_drag_mouse0
            # Normalize delta to [-180, 180]
            while delta > 180:
                delta -= 360
            while delta < -180:
                delta += 360
            self.set_deskew_angle(self._deskew_drag_start_angle + delta)
            notify = getattr(self, 'on_deskew_angle_changed', None)
            if notify is not None:
                notify(self.deskew_angle)
            return

        if self.state == DRAG_CROP_SHAPE:
            screen_dx = x - self.x0
            screen_dy = y - self.y0
            if (abs(screen_dx) > self._split_click_slop
                    or abs(screen_dy) > self._split_click_slop):
                self.crop_shape_moved = True
            # Dragging a frame edge (not a vertex) resizes the AABB; a
            # click-without-drag still inserts a middle point on release.
            if (self.crop_shape_drag_index is None
                    and self.crop_shape_edge_insert is not None
                    and self.crop_shape_moved):
                self.crop_shape_edge_insert = None
                self.state = self._classify_resize_only(self.x0, self.y0)
                self.fixed_ratio = False
                # Fall through to normal crop resize below.
            else:
                if self.crop_shape_drag_index is not None:
                    idx = self.crop_shape_drag_index
                    abs_x, abs_y = self._screen_to_image_xy(x, y)
                    # Pulling a handle past/on the marco grows or moves the
                    # AABB; top/bottom handles resize the frame height.
                    self._place_shape_vertex_at_image(
                        idx, abs_x, abs_y,
                        self.crop_shape_x0, self.crop_shape_y0)
                self.render()
                return

        if self.state == DRAG_SPLIT:
            t, l, r, b = self.get_corners()
            width = float(max(r - l, 1))
            screen_dx = x - self.x0
            screen_dy = y - self.y0
            if (abs(screen_dx) > self._split_click_slop
                    or abs(screen_dy) > self._split_click_slop):
                self.split_moved = True
            dx = screen_dx * float(self.scale)
            delta_x = dx / width
            if self.split_drag_all and self.split_points0 is not None:
                if not self.split_moved:
                    return
                # Horizontal drag of the whole cut; expand left/right if needed.
                abs_x, _abs_y = self._screen_to_image_xy(x, y)
                if abs_x < self.left or abs_x > self.right:
                    if self.split_customized or len(self.split_points0) > 2:
                        self._mark_split_customized()
                    self._expand_or_move_aabb_for_point(
                        abs_x, (self.top + self.bottom) * 0.5,
                        0.0 if abs_x < self.left else 1.0, 0.5)
                width = float(max(self.right - self.left, 1))
                abs_xs0 = [
                    self.l0 + p[0] * (self.r0 - self.l0)
                    for p in self.split_points0]
                abs_x0 = sum(abs_xs0) / float(len(abs_xs0))
                shift = clamp(abs_x, 0.0, float(self.w)) - abs_x0
                new_pts = []
                for xf, yf in self.split_points0:
                    ax = self.l0 + float(xf) * (self.r0 - self.l0) + shift
                    nx = clamp((ax - self.left) / width, 0.0, 1.0)
                    y_lo, y_hi = self._crop_shape_y_bounds_at(nx)
                    old_lo, old_hi = 0.0, 1.0
                    if self.crop_shape_is_nonrect():
                        old_lo, old_hi = self._crop_shape_y_bounds_at(xf)
                    if old_hi > old_lo + 1e-12:
                        ty = (float(yf) - old_lo) / (old_hi - old_lo)
                    else:
                        ty = float(yf)
                    ny = y_lo + clamp(ty, 0.0, 1.0) * (y_hi - y_lo)
                    new_pts.append([nx, ny])
                self.split_points = new_pts
                self._clamp_split_to_crop_shape()
                self._mark_split_customized()
            elif self.split_drag_index is not None:
                idx = self.split_drag_index
                abs_x, abs_y = self._screen_to_image_xy(x, y)
                self._place_split_vertex_at_image(idx, abs_x, abs_y)
                if self.split_moved:
                    self._mark_split_customized()
            self.render()
            return

        dx = (x - self.x0) * float(self.scale)
        dy = (y - self.y0) * float(self.scale)
        if self.fixed_ratio:
            ratio = (self.r0-self.l0) * 1. / (self.b0 - self.t0)
            if self.state in (DRAG_TR, DRAG_BL): ratio = -ratio
            if abs(dx/ratio) > abs(dy):
                dy = int(round(dx / ratio))
            else:
                dx = int(round(dy * ratio))
        new_top, new_left, new_right, new_bottom = self.get_corners()
        if self.state == DRAG_C:
            # A center drag bumps into the edges
            if dx > 0:
                dx = min(dx, self.w - self.r0)
            else:
                dx = max(dx, -self.l0)
            if dy > 0:
                dy = min(dy, self.h - self.b0)
            else:
                dy = max(dy, -self.t0)
        if self.state in (DRAG_TL, DRAG_T, DRAG_TR, DRAG_C):
            new_top = self.t0 + dy
        if self.state in (DRAG_TL, DRAG_L, DRAG_BL, DRAG_C):
            new_left = self.l0 + dx
        if self.state in (DRAG_TR, DRAG_R, DRAG_BR, DRAG_C):
            new_right = self.r0 + dx
        if self.state in (DRAG_BL, DRAG_B, DRAG_BR, DRAG_C):
            new_bottom = self.b0 + dy
        # Keep every type of drag within the image bounds
        if new_top < 0:
            new_top = 0
        if new_left < 0:
            new_left = 0
        if new_right > self.w:
            new_right = self.w
        if new_bottom > self.h:
            new_bottom = self.h
        # A drag never moves left past right and so on
        if self.state != DRAG_C:
            new_top = min(self.bottom-1, new_top)
            new_left = min(self.right-1, new_left)
            new_right = max(self.left+1, new_right)
            new_bottom = max(self.top+1, new_bottom)

        self.set_crop(new_top, new_left, new_right, new_bottom)

    def drag_end(self, x, y):
        if not hasattr(self, 'left') or self._image is None:
            self.state = DRAG_NONE
            self._drag_history_snapshot = None
            return
        if self.state == DRAG_DESKEW:
            self.state = DRAG_NONE
            self._drag_history_snapshot = None
            notify = getattr(self, 'on_deskew_angle_changed', None)
            if notify is not None:
                notify(self.deskew_angle)
            return
        if (self.state == DRAG_SPLIT and self.split_drag_all
                and not self.split_moved and self.split_edge_insert):
            # Click on the line (no drag): insert a vertex.
            idx, xf, yf = self.split_edge_insert
            self.split_points.insert(idx, [xf, yf])
            self._mark_split_customized()
        if (self.state == DRAG_CROP_SHAPE
                and not self.crop_shape_moved
                and self.crop_shape_edge_insert
                and self.crop_shape_drag_index is None):
            # Click on the frame edge (no drag): insert a middle point.
            idx, xf, yf = self.crop_shape_edge_insert
            self.crop_shape_points.insert(idx, [xf, yf])
            self._mark_crop_shape_customized()
            self._clamp_split_to_crop_shape()
        self.split_drag_all = False
        self.split_points0 = None
        self.split_edge_insert = None
        self.split_drag_index = None
        self.crop_shape_drag_index = None
        self.crop_shape_edge_insert = None
        self.set_crop(self.top, self.left, self.right, self.bottom)
        self.state = DRAG_NONE
        self._commit_drag_history()

    def _flip_dimensions(self):
        self.w, self.h = self.h, self.w
        self.round_x, self.round_y = self.round_y, self.round_x

    def rotate_ccw(self, record=False):
        if record:
            self.push_history()
        self._flip_dimensions()
        r = self.rotation
        if   r == 1: r = 8
        elif r == 8: r = 3
        elif r == 3: r = 6
        elif r == 6: r = 1
        self.rotation = r

    def rotate_cw(self, record=False):
        if record:
            self.push_history()
        self._flip_dimensions()
        r = self.rotation
        if   r == 1: r = 6
        elif r == 6: r = 3
        elif r == 3: r = 8
        elif r == 8: r = 1
        self.rotation = r

    inverse = {1: 1, 3:3, 6:8, 8:6}

    def set_rotation(self, rotation):
        if rotation not in (1, 3, 6, 8):
            raise ValueError('Unsupported rotation %r' % rotation)

        self._rotation = rotation
        self.image_or_rotation_changed()

    def get_rotation(self):
        return self._rotation
    rotation = property(get_rotation, set_rotation, None,
            'Set image rotation')

def image_rotation(i):
    if not hasattr(i, '_getexif'):
        return 1
    exif = i._getexif()
    if not isinstance(exif, dict):
        return 1
    result = exif.get(0x112, None)
    return result or 1


def image_round(i):
    """Return (horizontal block size, vertical block size).

    JPEG MCU size comes from Pillow's decoder ``layer`` metadata. In-memory
    edits (deskew, etc.) may keep format='JPEG' without ``layer`` — treat
    those like non-JPEG and use 1×1 so crop handles stay free.
    """
    if getattr(i, "format", None) in ("JPEG", "MPO") and hasattr(i, "layer"):
        try:
            layers = i.layer
            if layers:
                x = max(xsamp for _id, xsamp, ysamp, _qtable in layers)
                y = max(ysamp for _id, xsamp, ysamp, _qtable in layers)
                return x * 8, y * 8
        except (TypeError, ValueError, AttributeError):
            pass
    return 1, 1


def detect_skew_angle(image, limit=15.0, coarse=0.5, fine=0.05):
    """Estimate deskew angle in degrees (CCW positive, PIL convention).

    Prefers the specialized ``deskew`` package (Hough-based via scikit-image).
    Falls back to a projection-profile search if it is not installed.
    """
    try:
        import numpy as np
        from deskew import determine_skew
    except ImportError:
        np = None
        determine_skew = None

    gray = image.convert("L")
    # Downscale large pages for speed; keep enough detail for line detection.
    max_w = 1200
    if gray.size[0] > max_w:
        nh = max(1, int(round(gray.size[1] * (max_w / float(gray.size[0])))))
        gray = gray.resize((max_w, nh), Image.BILINEAR)

    if determine_skew is not None and np is not None:
        arr = np.asarray(gray)
        try:
            # deskew.accepts min/max in degrees; return value is degrees CCW.
            angle = determine_skew(
                arr,
                min_angle=-float(limit),
                max_angle=float(limit),
            )
        except TypeError:
            # Older deskew builds may not accept min_angle/max_angle.
            angle = determine_skew(arr)
        except Exception:
            angle = None
        if angle is not None and not (isinstance(angle, float) and math.isnan(angle)):
            ang = float(angle)
            ang = clamp(ang, -float(limit), float(limit))
            return round(ang, 2)

    # Fallback: horizontal projection-profile variance (numpy only).
    if np is None:
        try:
            import numpy as np
        except ImportError:
            return 0.0

    def score(angle):
        rot = gray.rotate(angle, resample=Image.BILINEAR, fillcolor=255)
        arr = np.asarray(rot, dtype=np.float32)
        proj = (255.0 - arr).mean(axis=1)
        return float(proj.var())

    best_angle = 0.0
    best_score = -1.0
    angle = -float(limit)
    while angle <= limit + 1e-9:
        s = score(angle)
        if s > best_score:
            best_score = s
            best_angle = angle
        angle += coarse

    lo = max(-limit, best_angle - coarse)
    hi = min(limit, best_angle + coarse)
    angle = lo
    while angle <= hi + 1e-9:
        s = score(angle)
        if s > best_score:
            best_score = s
            best_angle = angle
        angle += fine

    return round(float(best_angle), 2)


def apply_deskew_to_file(path, angle_deg):
    """Rotate image file by angle_deg (CCW) and overwrite. Return error or None."""
    path = os.path.abspath(path)
    if abs(float(angle_deg)) < 1e-6:
        return None
    tmp = path + ".cropgui-deskewtmp"
    try:
        img = Image.open(path)
        fmt = (img.format or "").upper()
        rotated = rotate_image(img, angle_deg, expand=True)
        save_kw = {}
        if fmt in ("JPEG", "MPO") or path.lower().endswith((".jpg", ".jpeg")):
            if rotated.mode not in ("RGB", "L"):
                rotated = rotated.convert("RGB")
            save_kw["quality"] = 95
            if "exif" in getattr(img, "info", {}):
                save_kw["exif"] = img.info["exif"]
            rotated.save(tmp, format="JPEG", **save_kw)
            os.replace(tmp, path)
            subprocess.call(
                ["exiftool", "-overwrite_original", "-Orientation=1", "-n", path],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        else:
            if fmt:
                rotated.save(tmp, format=fmt, **save_kw)
            else:
                rotated.save(tmp, **save_kw)
            os.replace(tmp, path)
    except (OSError, IOError, ValueError, TypeError) as detail:
        return str(detail)
    finally:
        try:
            if os.path.isfile(tmp):
                os.remove(tmp)
        except OSError:
            pass
    return None


def rotate_image_file(path, direction):
    """Permanently rotate an image file 90° on disk.

    direction: 'ccw' (counter-clockwise) or 'cw' (clockwise).
    Returns None on success, or an error message string.
    """
    path = os.path.abspath(path)
    if direction not in ('ccw', 'cw'):
        return _("Invalid rotation direction")
    try:
        img = Image.open(path)
        fmt = (img.format or "").upper()
    except (OSError, IOError) as detail:
        return str(detail)

    # jpegtran: 90 = CW, 270 = CCW. PIL ROTATE_90 = CCW, ROTATE_270 = CW.
    if direction == 'ccw':
        jpeg_degrees = "270"
        pil_op = Image.ROTATE_90
    else:
        jpeg_degrees = "90"
        pil_op = Image.ROTATE_270

    tmp = path + ".cropgui-rotatetmp"
    try:
        if fmt in ("JPEG", "MPO"):
            command = ["jpegtran", "-rotate", jpeg_degrees, "-copy", "all",
                       "-outfile", tmp, path]
            if platform.system() != "Windows":
                command = ["nice"] + command
            try:
                rc = subprocess.call(command)
            except OSError as detail:
                return _("Failed to run jpegtran: %s") % detail
            if rc != 0 or not os.path.isfile(tmp):
                return _("jpegtran failed while rotating %s") % os.path.basename(path)
            os.replace(tmp, path)
            subprocess.call(
                ["exiftool", "-overwrite_original", "-Orientation=1", "-n", path],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        else:
            rotated = img.transpose(pil_op)
            save_kw = {}
            if fmt in ("PNG",):
                save_kw["optimize"] = True
            elif fmt in ("TIFF", "TIF"):
                pass
            try:
                if fmt:
                    rotated.save(tmp, format=fmt, **save_kw)
                else:
                    rotated.save(tmp, **save_kw)
            except (OSError, IOError, ValueError) as detail:
                return str(detail)
            os.replace(tmp, path)
    except (OSError, IOError) as detail:
        return str(detail)
    finally:
        try:
            if os.path.isfile(tmp):
                os.remove(tmp)
        except OSError:
            pass
    return None


_desktop_name = None
def desktop_name():
    global _desktop_name
    if not _desktop_name:
        _desktop_name = getoutput("""
            test -f ${XDG_CONFIG_HOME:-~/.config}/user-dirs.dirs && . ${XDG_CONFIG_HOME:-~/.config}/user-dirs.dirs
            echo -n ${XDG_DESKTOP_DIR:-$HOME/Desktop}""")
        if (not os.path.isdir(_desktop_name)
                or not os.access(_desktop_name, os.W_OK)):
            _desktop_name = os.expanduser("~")
    return _desktop_name

def output_name(image_name):
    dirname = os.path.dirname(image_name)
    basename = os.path.basename(image_name)
    if not os.access(dirname, os.W_OK):
        image_name = os.path.join(desktop_name(), basename)
    base, ext = os.path.splitext(image_name)
    target = base + "-crop.jpg"
    return target
