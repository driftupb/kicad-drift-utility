These are MANUAL tools developed AUTONOMOUSLY by Gemini Neon with my requests, feedback, opinions.
If you find a bug, ask a LLM to fix it and start a PR. A or just post an issue and a LLM will validate it and a LLM wil commit a fix. 
A LLM will also auto-generate the commit message ( For this commit included - hi Copilot ). Welcome to 2027.

# KiCad Drift Utility

Modular **4-plugin KiCad 9/10 GUI Plugin Suite** built on KiCad's official **IPC API (`kicad-python`)** + **`wxPython`**, packaged for one-click installation through KiCad's **Plugin & Content Manager (PCM)**.

---

## Included Plugins (Install Individually via PCM)

| # | Plugin | Target Editor | Highlights |
| :- | :--- | :--- | :--- |
| **1** | **Drift Fab & Layout Assistant** | PCB Editor (`pcb`) | Merged Stackup/DRC/Netclasses with live 2D cross-section, Smart Decoupling Fanout (auto plane detect + already-routed skip), **Via Stitch Undoer**, CP-SAT Silkscreen RefDes & Leader Arrows, and **QSPICE / LTspice PDN Impedance Inspector** with Murata/TDK vendor SPICE matching |
| **2** | **Drift Schematic EE Inspector** | Schematic / Project | EE, Geometry & Constraint Audit, Live Subcircuit Telemetry Badges (`f_c`, `Vout`, `I_LED`), Power Tree, Signal Tracer, Inter-Sheet XRefs, Bulk Property Grid, Symbol Sync, Revision/Netlist Diff, Zero-Write Sidecar Crop Viewer, and one-click dismissible review badges |
| **3** | **Drift Library & 3D Hygiene** | Project / Libraries | Symbol Library Linter, 3D Link Auditor with one-click `${KIPRJMOD}` portability fixer, and KiCad Stock Part Cloner |
| **4** | **Drift STM32CubeMX Pin Bridge** | Schematic / Project | Auto-discovers `.ioc`/`.ioc2` files, compares MCU pinouts through series resistors, previews pins in Sidecar Crop Viewer, and pins auto-clearing mismatch badges |

---

## Install via KiCad Plugin & Content Manager (PCM)

### 1. Enable the KiCad IPC API (KiCad 9 / 10)
1. Open KiCad → **Preferences → Preferences... → Plugins**
2. Check **Enable KiCad API** and click **OK**.

### 2. Add this PCM Repository
1. Open KiCad → **Plugin and Content Manager**
2. Click **Manage...** (next to the Repository dropdown) → **+** (Add)
3. Paste the repository URL:
   - **GitHub (for anyone, once pushed to GitHub):**
     ```text
     https://raw.githubusercontent.com/driftupb/kicad-drift-utility/main/repository.json
     ```
   - **Local offline testing (on this machine before pushing):**
     Run `python scripts/build_pcm_repo.py` and add the printed `file:///.../local-pcm/repository.json` URL.
4. Select **KiCad Drift Utility Plugins** in the Repository dropdown, pick any of the 4 plugins, and click **Install** → **Apply Pending Changes**.

---

## Publishing Updates

Whenever you bump a plugin version in `plugins/<name>/metadata.json`:

```powershell
# Rebuild all 4 self-contained PCM ZIPs, resources.zip, packages.json, and repository.json
python scripts/build_pcm_repo.py

# Verify manifests, isolated ZIP extraction, and tests
python -m pytest tests -q --tb=short

# Commit and push — anyone subscribed to repository.json receives the update automatically in PCM!
git add -A
git commit -m "Release v1.0.x"
git push origin main
```

If you host this repository under a different GitHub owner/name, pass `--base-url`:
```powershell
python scripts/build_pcm_repo.py --base-url "https://raw.githubusercontent.com/<owner>/<repo>/main"
```

---

## License

MIT License — see [LICENSE](LICENSE).
