# AutoSage Dataset Attributions & Provenance

This document records verified upstream citations, licences, checksums, and known metadata discrepancies for all **five** research dataset providers used locally by AutoSage.

**Important:** No raw datasets, extracted archives, precise GPS traces, or research SQLite databases are committed to public version control. Machine-readable audit records live in [dataset_licence_audit.csv](../reports/data/dataset_licence_audit.csv).

---

## 1. Vehicle Energy Dataset (VED)
- **Authors:** Geunseob Oh, David J. LeBlanc, Huei Peng (University of Michigan)
- **Repository:** https://github.com/gsoh/VED
- **Publication / DOI:** *IEEE Transactions on Intelligent Transportation Systems*, 2020 (`10.1109/TITS.2020.3035596`)
- **Licence:** **Apache-2.0** (verified via GitHub API)
- **Local Files & SHA-256:**
  - `data/raw/ved/VED_DynamicData_Part1.7z` (`82,723,769` B) — `44d53754fd39e196171ec09f123604375d0248d5c06a97d6695ef0e22a948c61`
  - `data/raw/ved/VED_DynamicData_Part2.7z` (`93,662,910` B) — `a235c894e619a9e06b6c28c6e68593e26f4b168265cd2c45a0f3a43e646bc701`
  - `data/raw/ved/VED_Static_Data_ICE&HEV.xlsx` (`21,193` B) — `addb23d937ef7d943620755f478cc5a24316a7d61dee232ffbfd9b6e50986dae`
  - `data/raw/ved/VED_Static_Data_PHEV&EV.xlsx` (`9,763` B) — `e0f2b4d7a360074c17fd00068d8d8bf898f0e650f0cdda43c7e10883f6bf9340`
- **Privacy:** Dynamic CSVs contain precise GPS coordinates (`Latitude[deg]`, `Longitude[deg]`). Redistributable demo replay (`data/runtime/replay_ved_apache2.csv`) strips all GPS columns and uses ICE vehicles only.

## 2. CANdid
- **Authors:** Tomas Howson, Alexander Rohl, Matthew Roughan, Martin White, James Zanotti (University of Adelaide)
- **Source / DOI:** https://adelaide.figshare.com/articles/dataset/CANdid/29068553 (`10.25909/29068553.v2`, v2, 2025-05-15)
- **Licence:** **CC BY 4.0** (verified via Figshare API v2)
- **Privacy:** Real-world `*_GPS.log` files must remain local only. Control-action annotations are normal driving events, not mechanical faults.
- **Modifications:** Overlapping continuous CAN captures flagged `overlapping_capture=1` and excluded from frame-count aggregation; interruption rows linked to `data/metadata/candid_interruptions.csv` via verified timestamp intervals.

## 3. Traffic, Driving Style and Road Surface Condition (`Opel_Peugeot`)
- **Creators:** Giuseppe Loseto / SisInfLab Research Group, Polytechnic University of Bari
- **Source:** https://www.kaggle.com/datasets/gloseto/traffic-driving-style-road-surface-condition (v1, 2019-04-19)
- **Recommended Citation:** Michele Ruta, Floriano Scioscia, Giuseppe Loseto, Agnese Pinto, Eugenio Di Sciascio. *"Machine learning in the Internet of Things: A semantic-enhanced approach."* Semantic Web Journal, 10(1):183–204, 2018 (`10.3233/SW-180314`).
- **Licence Status:** **Apache-2.0 (PARTIALLY CONFIRMED — description only).** Kaggle API v1 reports `licenseName: "Other (specified in description)"`, while the rendered Kaggle dataset description specifies Apache License 2.0.
- **Local Archive:** `data/opel_peugeot/archive.zip` (`1,055,720` B) — `01ff95d7ef55dd740c4036726ca5ecc4173584ccf719c385161961e5a4922b94`

## 4. `OBD2_panel_opel_2012` (`Opel_Corsa_D`)
- **Creator:** Pedro (`pedro2025` on Kaggle)
- **Source:** https://www.kaggle.com/datasets/pedro2025/obd2-panel-opel-2012 (v10, 2026-10-03; related tooling repo `pedro2025-prog/obd2-live-panel` reports `NOASSERTION` separately)
- **Licence Status:** **CC BY 4.0 (Attribution 4.0 International) — CONFIRMED** via Kaggle API v1 (`licenseName: "Attribution 4.0 International (CC BY 4.0)"`) AND exact byte-for-byte uncompressed size match (`941,959,019` B local == `941,959,019` B Kaggle `totalBytes`).
- **Local Archive:** `data/unverified/archive (1).zip` (`142,933,825` B; historical folder name retained to avoid breaking provenance paths) — `56b14f04c0ee48749f28f8ea4c8030971cbe5b38fb4cba5862f9f6e21d51b985`
- **Privacy / Notes:** Single 2012 Opel Corsa D 1.2 petrol manual vehicle; Europe/Warsaw naive timestamps preserved without invented UTC where absent; `FUEL_USAGE_ML_MIN` is derived/estimated (held `NULL` for direct flow rate).

## 5. AutoSense-Data: OBD-II Dataset (`AutoSense`)
- **Authors:** Karim Lounis, Hadjer Mekki, Wissam Hadjab
- **Figshare / DOI:** https://figshare.com/articles/dataset/AutoSense-Data_OBD-II_Dataset/35212381 (`10.6084/m9.figshare.35212381.v1`, v1, 2026-12-03)
- **GitHub:** https://github.com/AbouAbdallah-Lounis/AutoSense-Data-OBD-II-Dataset
- **Required Citation:** Karim Lounis, Hadjer Mekki, and Wissam Hadjab. *"AutoSense-ML: A Multi-Label Machine Learning Solution for Powertrain Fault Detection Using Temporal OBD-II Data"*. Proc. 2026 International Conference on Cybertechnology and Future Networks, Nov 25–26, 2026, Prague, Czech Republic, Springer, 2026. (Also cited in README as *DieselOBD*, 2025.)
- **Licence Status:** **CC BY 4.0 (PARTIALLY CONFIRMED — README/description only).** Both `README.md` and the Figshare description explicitly release the dataset under CC BY 4.0, **however** the structured `license` metadata fields on both Figshare API v2 and GitHub API return `null`.
- **Local Files (MD5 verified against Figshare manifest):**
  - `data/raw/autosense/MASTER_TRAIN_X.xlsx` (`8,995,072` B) — `4af148292731d3e16429a71fc4edd4de060930e9a0e2476f9389214c8bb9af32`
  - `data/raw/autosense/MASTER_TEST_X.xlsx` (`2,531,527` B) — `9f4047f5964a450e03fa96de4b4927c09171998713e4222e5285cae3a0c1b1d4`
  - `data/raw/autosense/FILE.cbf` (`1,194,568` B) — `a5c18656b541866bb72db7a9a303deb17ced98b653d2f43c2f62050f096e397d`
- **Critical AutoSage Modifications / Unit Corrections:**
  Raw Excel columns contradict the dataset README unit table. Inspection of `FILE.cbf` headers and physical distributions confirmed:
  - `ECT`, `IAT`, `AAT`: stored in **°F** → converted via `(x - 32) × 5/9` to **°C**
  - `MAP`, `BARO`, `FRP`: stored in **psi** → converted via `× 6.894757` to **kPa**
  - `MAF`: stored in **lb/s** → converted via `× 453.59237` to **g/s**
  - `VSS`: stored in **km/h** (converted from integer mph `× 1.609`; rounded integers in Run 2)
  - `VPWR`: **V** (ECU Control Module Voltage — stored separately from `obd_adapter_voltage_v`)
