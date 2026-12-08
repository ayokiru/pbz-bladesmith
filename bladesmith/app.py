"""Bladesmith desktop window (pywebview + Edge WebView2). The page lives in web/, this is its Python API."""
from __future__ import annotations

import base64
import json
import os
import shutil
import threading
import traceback
from datetime import datetime
from pathlib import Path

import webview

from . import catalog, config, images, recipe, texrecolor
from .config import Config, ConfigError
from .game import Game
from .recolor import PRESET_DIR, TINTS

WEB = Path(__file__).with_name("web")
INSTALLED = config.USER_DIR / "installed.json"
LOG_FILE = config.USER_DIR / "bladesmith.log"  # what users attach to a bug report
PAK_EXT = (".pak", ".utoc", ".ucas")


def short(pkg: str | None) -> str:
    return (pkg or "?").rsplit("/", 1)[-1]


class Api:
    # pywebview exposes every public attribute to JavaScript and walks it recursively, so state is kept private
    def __init__(self, cfg: Config | None = None):
        self._cfg = cfg
        self._game: Game | None = None
        self._window: webview.Window | None = None
        self._lock = threading.Lock()

    # --- helpers --------------------------------------------------------------------------------------
    @staticmethod
    def _file_log(text: str) -> None:
        try:
            LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
            with open(LOG_FILE, "a", encoding="utf-8") as f:
                f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {text}\n")
        except OSError:
            pass

    def _log(self, msg: str) -> None:
        self._file_log(msg)
        if self._window:
            try:
                self._window.evaluate_js(f"window.onLog && window.onLog({json.dumps(msg)})")
            except Exception:
                pass  # a broken log line must never stop a build

    @staticmethod
    def _data_url(p: Path) -> str:
        return "data:image/png;base64," + base64.b64encode(p.read_bytes()).decode()

    @staticmethod
    def _registry() -> dict:
        return json.loads(INSTALLED.read_text(encoding="utf-8")) if INSTALLED.exists() else {}

    @staticmethod
    def _save_registry(reg: dict) -> None:
        INSTALLED.parent.mkdir(parents=True, exist_ok=True)
        INSTALLED.write_text(json.dumps(reg, indent=2), encoding="utf-8")

    # --- called from JavaScript -------------------------------------------------------------------------
    def init(self) -> dict:
        """Everything the page needs, or {"setup": ...} when the game or a requirement is missing.
        The first run extracts weapon assets from the game (a few minutes)."""
        try:
            return self._init()
        except Exception as e:
            self._file_log("init failed\n" + traceback.format_exc())
            raise RuntimeError(f"{type(e).__name__}: {e}. Details are in {LOG_FILE}") from None

    def _init(self) -> dict:
        with self._lock:
            if self._cfg is None:
                try:
                    self._cfg = config.load()
                except ConfigError as e:
                    return {"setup": {"kind": e.kind, "message": str(e), "url": config.DOTNET_URL if e.kind == "dotnet" else None}}
            self._log("Reading the game...")
            self._game = Game(self._cfg)
            if not (self._cfg.cache_dir / "catalog.json").exists():
                self._log("First run: collecting weapons (about a minute)...")
            ws = catalog.cached(self._game)
            if not (self._cfg.cache_dir / "trails.json").exists():
                self._log("First run: indexing trail effects (a few minutes)...")
            lib = catalog.trail_library(self._game, ws)
            self._log("Loading weapon pictures...")
            try:
                imgs = images.weapon_images(self._game)
            except Exception as e:  # pictures are a nicety: the builder works without them
                self._file_log("weapon pictures failed\n" + traceback.format_exc())
                self._log(f"No weapon pictures this time ({type(e).__name__}: {e}). Details are in {LOG_FILE}")
                imgs = {}
            names = catalog.display_names()
            presets = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(PRESET_DIR.glob("*.json"))]
            weapons = []
            for w in ws:
                weapons.append({
                    "key": w.key,
                    "name": names.get(w.key, w.key),
                    "named": w.key in names,
                    "kind": w.kind,
                    "family": w.kind.split("+")[0],
                    "fades": w.fades,
                    "blades": len(w.slots),
                    "skinnable": bool(w.slots) and all(s.mesh for s in w.slots),
                    "scabbard": any(s.scabbard for s in w.slots),
                    "scab_sockets": [s.scabbard_socket for s in w.slots],
                    "phantom_mesh": w.key in recipe.PHANTOM_MESH,
                    "tested": w.key in catalog.TESTED,
                    "img": self._data_url(imgs[w.key]) if w.key in imgs else None,
                    "trails": [{"tag": t.tag, "system": t.system, "name": short(t.system)}
                               for t in w.trails if not t.tag.startswith("Kick")],
                })
            self._log(f"{len(weapons)} weapons, {len(lib)} trail effects ready.")
            return {
                "weapons": weapons,
                "trails": [{"pkg": p, "name": short(p), **info} for p, info in lib.items()],
                "presets": [{"id": p["id"], "description": p.get("description", ""),
                             "systems": [s.lower() for s in p["systems"]]} for p in presets],
                "tints": [{"id": k, "hue": h} for k, h in TINTS.items()],
            }

    def choose_game_folder(self) -> dict:
        res = self._window.create_file_dialog(webview.FOLDER_DIALOG)
        if not res:
            return {"ok": False}
        folder = Path(res[0] if isinstance(res, (list, tuple)) else res)
        if not config.is_game_dir(folder):
            return {"ok": False, "error": f"No game files in ProjectPBZ\\Content\\Paks inside {folder}. Pick the folder Steam installed the game to."}
        config.save_game_dir(folder)
        return {"ok": True}

    def open_url(self, url: str) -> None:
        if url == config.DOTNET_URL:  # the only link the page opens
            os.startfile(url)

    def build(self, r: dict, install: bool) -> dict:
        with self._lock:
            try:
                name = recipe.pak_name(r)
                if install and name not in self._registry() and any((self._cfg.mods_dir / (name + e)).exists() for e in PAK_EXT):
                    return {"ok": False, "error": f"~mods already has a {name} that Bladesmith did not make. Pick another pak name."}
                out = self._cfg.cache_dir.parent / "out" / name
                self._log(f"Building {name}...")
                utoc, log, sources = recipe.run(self._game, r, self._cfg.cache_dir / "stage", out, allow_mismatch=True)
                for line in log:
                    self._log(line)
                if install:
                    self._cfg.mods_dir.mkdir(exist_ok=True)
                    for ext in PAK_EXT:
                        shutil.copy2(utoc.with_suffix(ext), self._cfg.mods_dir / (name + ext))
                    reg = self._registry()
                    reg[name] = {"recipe": dict(r, pak_name=name), "date": datetime.now().strftime("%Y-%m-%d %H:%M"),
                                 "game": self._game.fingerprint(), "sources": sources}
                    self._save_registry(reg)
                    self._log(f"Installed into {self._cfg.mods_dir}")
                return {"ok": True, "folder": str(out)}
            except PermissionError:
                return {"ok": False, "error": "A mod file is locked. Close the game and try again."}
            except Exception as e:
                self._file_log("build failed\n" + traceback.format_exc())
                return {"ok": False, "error": f"{e} (details in {LOG_FILE})"}

    def blade_palette(self, key: str) -> dict:
        """The colored areas of a look's blade texture, for "Blade color" (first call per look reads ~12 MB)."""
        with self._lock:
            try:
                slots = catalog.load_weapon(self._game, key, with_fade=False).slots
                _, tex, _ = texrecolor.blade_material(self._game, slots[0].mesh)
                return {"ok": True, "colors": texrecolor.palette(*texrecolor.texture_files(self._game, tex))}
            except Exception as e:
                self._file_log(f"palette of {key} failed\n" + traceback.format_exc())
                return {"ok": False, "error": str(e)}

    def installed(self) -> list[dict]:
        """Paks this program installed that are still in ~mods (entries for paks deleted by hand are dropped).
        After a game update each one also lists "stale": the game files it was built from that the update changed."""
        with self._lock:
            reg = self._registry()
            alive = {n: v for n, v in reg.items() if (self._cfg.mods_dir / (n + ".pak")).exists()}
            changed = alive != reg
            out = []
            for n, v in sorted(alive.items()):
                stale = []
                if v.get("sources") and v.get("game") != self._game.fingerprint():
                    try:
                        stale = recipe.sources_changed(self._game, v["sources"])
                    except Exception:
                        self._file_log(f"checking {n} after a game update failed\n" + traceback.format_exc())
                    else:
                        if not stale:  # nothing it uses changed: remember that this game version is fine
                            v["game"], changed = self._game.fingerprint(), True
                out.append({"name": n, **{k: x for k, x in v.items() if k != "sources"}, "stale": [short(p) for p in stale]})
            if changed:
                self._save_registry(alive)
            return out

    def rebuild(self, name: str) -> dict:
        """Build an installed pak again from its own recipe, with the game as it is now."""
        entry = self._registry().get(name)
        if entry is None:
            return {"ok": False, "error": f"Bladesmith didn't install {name}."}
        return self.build(entry["recipe"], install=True)

    def uninstall(self, name: str) -> dict:
        with self._lock:
            reg = self._registry()
            if name not in reg or not recipe.PAK_NAME.match(name):  # only paks this program installed
                return {"ok": False, "error": f"Bladesmith didn't install {name}, so it won't remove it."}
            try:
                for ext in PAK_EXT:
                    (self._cfg.mods_dir / (name + ext)).unlink(missing_ok=True)
            except PermissionError:
                return {"ok": False, "error": "A mod file is locked. Close the game and try again."}
            del reg[name]
            self._save_registry(reg)
            self._log(f"Removed {name} from {self._cfg.mods_dir}")
            return {"ok": True}

    def save_recipe(self, r: dict) -> bool:
        res = self._window.create_file_dialog(webview.SAVE_DIALOG, save_filename=f"{r.get('pak_name', 'recipe')}.json",
                                              file_types=("Recipe (*.json)",))
        if not res:
            return False
        Path(res if isinstance(res, str) else res[0]).write_text(json.dumps(r, indent=2), encoding="utf-8")
        return True

    def open_recipe(self) -> dict | None:
        res = self._window.create_file_dialog(webview.OPEN_DIALOG, file_types=("Recipe (*.json)",))
        if not res:
            return None
        return json.loads(Path(res[0]).read_text(encoding="utf-8"))


def run(cfg: Config | None = None, debug: bool = False) -> None:
    api = Api(cfg)
    api._window = webview.create_window("Bladesmith", str(WEB / "index.html"), js_api=api,
                                        width=1280, height=820, min_size=(1024, 680), background_color="#141215")
    webview.start(debug=debug)
