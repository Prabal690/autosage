# AutoSense-Data Scientific Validation Report

## 1. Scientific Label & Leakage Audit
- **Dataset:** AutoSense-Data (`10.6084/m9.figshare.35212381.v1`), **8 diesel vehicles**, **152,315** rows (**35,205** deduplicated, **76.89%** exact duplicates).
- **Unit Correction Verified from `FILE.cbf`:** Raw XLSX contradicted README. AutoSage converted `ECT`/`IAT`/`AAT` (°F → °C), `MAP`/`BARO`/`FRP` (psi → kPa), and `MAF` (lb/s → g/s).
- **Label Caveat:** `has_active_dtc` reflects manually logged active DTC presence — **NOT** confirmed root-cause mechanical component failure, and zero active DTCs ≠ guaranteed fault-free.
- **Leakage Warning:** Official Train/Test files share **all 8 vehicles** (`3.95%` exact row overlap). High official-split scores measure *vehicle memorization*, NOT unseen-vehicle fault generalization.

## 2. Official Within-Vehicle Split (Leaky Baseline)
| Model | Accuracy | Balanced Acc | Precision | Recall | F1 | FAR | Size (KB) | Load ΔRSS (MB) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `logistic_regression` | 0.7977 | 0.8132 | 0.9092 | 0.7453 | 0.8191 | 0.1188 | 1.1 | 0.02 |
| `random_forest` | 1.0 | 1.0 | 1.0 | 1.0 | 1.0 | 0.0 | 142.38 | 1.07 |
| `gradient_boosting` | 0.9484 | 0.933 | 0.9226 | 1.0 | 0.9597 | 0.1339 | 27.77 | 0.03 |
| `isolation_forest_unsupervised` | 0.5869 | 0.6492 | 0.8834 | 0.378 | 0.5294 | 0.0796 | 349.81 | 0.66 |

## 3. Honest Leave-One-Vehicle-Out (LOVO, Deduplicated, Vehicle-Disjoint)
| Model | Accuracy | Balanced Acc | Precision | Recall | F1 | FAR | TN/FP/FN/TP |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | :--- |
| `logistic_regression` | 0.2487 | 0.2276 | 0.4428 | 0.28 | 0.3431 | 0.8247 | 1847/8692/17759/6907 |
| `random_forest` | 0.3336 | 0.2592 | 0.5291 | 0.4446 | 0.4832 | 0.9262 | 778/9761/13700/10966 |
| `gradient_boosting` | 0.3468 | 0.2717 | 0.5398 | 0.4588 | 0.496 | 0.9154 | 892/9647/13349/11317 |
| `isolation_forest_unsupervised` | 0.344 | 0.3102 | 0.5439 | 0.3944 | 0.4572 | 0.774 | 2382/8157/14938/9728 |

## 4. LOVO Ablation: Removing `AAT` and `BARO` Vehicle-ID Shortcuts
| Model | Accuracy | Balanced Acc | Precision | Recall | F1 | FAR |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| `logistic_regression` | 0.3233 | 0.2956 | 0.5246 | 0.3647 | 0.4303 | 0.7735 |
| `random_forest` | 0.4249 | 0.3394 | 0.5968 | 0.5525 | 0.5738 | 0.8738 |
| `gradient_boosting` | 0.4064 | 0.3311 | 0.5863 | 0.5187 | 0.5504 | 0.8564 |

## 5. Production Streaming `RollingAnomalyDetector` (Zero Fault Training)
- **All rows (`n=152,315`):** Accuracy `0.5247`, Balanced Acc `0.5092`, Alert/Recall on DTC-vehicles `0.5497`, False Alert Rate on no-DTC vehicles `0.5312`, Latency `0.0686 ms/sample`.
- *Interpretation:* A streaming anomaly detector detects transient operating excursions, NOT persistent stationary DTC status flags — high DTC-vehicle agreement is neither expected nor required without dynamic fault transients.

## 6. Scientific Conclusion
AutoSense is valuable as an external exploratory validation dataset, NOT sufficient to claim production supervised mechanical fault detection accuracy (only 8 diesel vehicles, single-vehicle DTC classes, strong vehicle-identity shortcuts). Production AutoSage remains deterministic rules + streaming RollingAnomalyDetector.
