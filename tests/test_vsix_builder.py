import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from xml.etree import ElementTree

from rzgit.core.vscode_socket import EXTENSION_ID
from rzgit.core.vsix_builder import build_vsix, extension_info
from rzgit.ui.vscode_extension_installer import EXTENSION_FOLDER


class VsixTests(unittest.TestCase):
    """The .vsix RZGit installs (spec §8, RZG-75)."""

    def test_the_extensions_identity(self):
        info = extension_info(EXTENSION_FOLDER)
        self.assertEqual(info.id, EXTENSION_ID)
        package = json.loads((EXTENSION_FOLDER / "package.json").read_text())
        self.assertEqual(package["main"], "./extension.js")
        self.assertEqual(package["activationEvents"], ["onStartupFinished"])
        self.assertNotIn("dependencies", package)  # no npm packages

    def test_the_package(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "x.vsix"
            info = build_vsix(EXTENSION_FOLDER, out)

            with zipfile.ZipFile(out) as vsix:
                names = set(vsix.namelist())
                manifest = ElementTree.fromstring(vsix.read("extension.vsixmanifest"))
                ElementTree.fromstring(vsix.read("[Content_Types].xml"))  # well formed
                self.assertEqual(vsix.read("extension/extension.js"),
                                 (EXTENSION_FOLDER / "extension.js").read_bytes())

        self.assertEqual(names, {"[Content_Types].xml", "extension.vsixmanifest",
                                 "extension/package.json", "extension/extension.js",
                                 "extension/README.md"})
        ns = {"v": "http://schemas.microsoft.com/developer/vsx-schema/2011"}
        identity = manifest.find("v:Metadata/v:Identity", ns)
        self.assertEqual((identity.get("Publisher"), identity.get("Id"),
                          identity.get("Version")),
                         (info.publisher, info.name, info.version))
        asset = manifest.find("v:Assets/v:Asset", ns)
        self.assertEqual(asset.get("Path"), "extension/package.json")
