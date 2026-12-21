# AutoSage Data Sources, Provenance & Licences

This file summarizes all **five** research dataset providers and repository runtime/reference files. For full citations, DOIs, SHA-256 checksums, and verification nuances, see [DATASET_ATTRIBUTIONS.md](docs/DATASET_ATTRIBUTIONS.md) and [dataset_licence_audit.csv](reports/data/dataset_licence_audit.csv).

**Publication Rule:** Never commit raw archives, extracted logs, precise GPS traces, `database/research/*.db`, model binaries, or unreviewed derived slices to a public repository.

---

## 1. Five Research Dataset Providers

| Dataset ID | Source / Origin & DOI | Scope & Record Types | Licence Status (Verified Dec 2026) | Storage Location (ignored) |
| :--- | :--- | :--- | :--- | :--- |
| **`VED`** | University of Michigan (`https://github.com/gsoh/VED`, DOI `10.1109/TITS.2020.3035596`) | 384 static entries (`264 ICE`, `93 HEV`, `24 PHEV`, `3 EV`); `22,436,808` dynamic observations across 54 weekly CSVs in `.7z` archives. | **Apache-2.0** (confirmed via GitHub API) | `data/raw/ved/` |
| **`CANdid`** | University of Adelaide (`https://adelaide.figshare.com/articles/dataset/CANdid/29068553`, DOI `10.25909/29068553.v2`) | 10 vehicles (Holden, Mazda, Subaru, Toyota); 70 capture sessions, 17 interruptions; `59,395,740` primary CAN frames + `30,432,028` overlapping frames (excluded from double-count) + 69 GPS logs + annotations. | **CC BY 4.0** (confirmed via Figshare API v2) | `data/raw/candid/` |
| **`Opel_Peugeot`** | SisInfLab, Polytechnic Univ. of Bari (`https://www.kaggle.com/datasets/gloseto/traffic-driving-style-road-surface-condition`, Ruta et al. 2018) | 2 vehicles (Opel Corsa, Peugeot 207); `24,957` observations across 4 CSVs with driving context labels. | **Apache-2.0 (PARTIALLY CONFIRMED — description only; Kaggle API says `Other`)** | `data/opel_peugeot/archive.zip` |
| **`Opel_Corsa_D`** | Pedro / Kaggle `OBD2_panel_opel_2012` (`https://www.kaggle.com/datasets/pedro2025/obd2-panel-opel-2012`, v10) | 1 vehicle (2012 Opel Corsa D 1.2 petrol manual); `998,036` primary OBD rows, `5,001` RE OBD rows, `2,700,472` CAN frames, `28` refueling events. Exact uncompressed size match: `941,959,019` B. | **CC BY 4.0** (confirmed via Kaggle API v1 + exact byte match) | `data/unverified/archive (1).zip` *(historical path retained)* |
| **`AutoSense`** | Lounis, Mekki & Hadjab (`https://figshare.com/articles/dataset/AutoSense-Data_OBD-II_Dataset/35212381`, DOI `10.6084/m9.figshare.35212381.v1`) | 8 diesel vehicles (ANCEL ELITE 610 scanner): `118,477` train + `33,838` test = `152,315` rows with 11 OBD-II PIDs + 14 binary DTC-association flags + `Mode`, plus raw `FILE.cbf` (`6,012` rows). **Units verified from `FILE.cbf`: °F, psi, lb/s, km/h.** | **CC BY 4.0 (PARTIALLY CONFIRMED — `README.md` & Figshare description; structured API license fields are `null`)** | `data/raw/autosense/` |

---

## 2. Privacy & Scientific Semantics Notes
- **Precise GPS Data:** `VED` and `CANdid` contain real-world geographic trajectories; raw GPS logs remain strictly local.
- **Fault-Label Semantics:**
  - `VED`, `CANdid`, `Opel_Peugeot`, and `Opel_Corsa_D` have **no verified mechanical fault labels**.
  - `AutoSense` provides **manually documented active DTC-association labels** across 8 diesel vehicles (5 with active DTCs, 3 with no active DTCs). DTC presence ≠ confirmed root-cause mechanical component failure, and zero active DTCs ≠ guaranteed mechanically fault-free.
  - **AutoSense leakage audit:** Both `MASTER_TRAIN_X.xlsx` and `MASTER_TEST_X.xlsx` contain the same 8 vehicles in 8 contiguous runs (within-vehicle split, `3.95%` exact row overlap across train/test, `76.5%` duplicate rows within train). Always evaluate with **vehicle-disjoint Leave-One-Vehicle-Out (LOVO)** splits alongside any official split.
- **Key Physical Distinctions:** `OAT` ≠ `IAT`, `engine_load_pct` ≠ `absolute_load_pct`, `fuel_economy_l_per_100km` ≠ `fuel_rate_lph`, `obd_adapter_voltage_v` ≠ guaranteed ECU `VPWR`, Corsa D `FUEL_USAGE_ML_MIN` is derived/estimated, `RPM == 0` ≠ ignition-off.

---

## 3. Repository Runtime & Reference Data Files

| File | Origin | Status |
| :--- | :--- | :--- |
| `data/runtime/replay_ved_apache2.csv` | Clean ICE-only slice derived from **VED** (Apache-2.0), zero GPS coordinates | Safe redistributable demo replay |
| `data/kb/dtc_starter.json` | AI-authored starter OBD-II DTC table | **UNVERIFIED — NOT SAE/ISO authoritative** |
| `data/kb/service_notes.txt` | AI-authored starter troubleshooting notes | **UNVERIFIED — NOT OEM documentation** |
| `data/metadata/*.csv` | Deterministic manifests, profiles, and signal registry | Local research metadata |
| `reports/data/dataset_licence_audit.csv` | SHA-256 checksums, URLs, DOIs, licence verification matrix | Verified Dec 2026 |
