import json
import unittest
from pathlib import Path

from bladesmith.recipe import PHANTOM_MESH

PREBUILT = Path(__file__).resolve().parents[1] / "bladesmith" / "data" / "prebuilt.json"


class PhantomMeshTests(unittest.TestCase):
    def test_every_entry_is_a_player_weapon_with_an_effect_mesh(self):
        data = json.loads(PREBUILT.read_text(encoding="utf-8"))
        keys = {w["key"] for w in (data["catalog"] if isinstance(data, dict) else data)}
        for weapon, mesh in PHANTOM_MESH.items():
            self.assertIn(weapon, keys)
            self.assertTrue(mesh.startswith("SM_FX_"), mesh)


if __name__ == "__main__":
    unittest.main()
