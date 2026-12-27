# Measurement Dataset Provenance

- **File**: `data/latency_trials_raw_210.csv`
- **Dataset**: Osman Bodur, Sami Çağlayan, Neslihan Demir, Günther Poszvek, and Friedrich Bleicher (2026). *Measurement dataset and analysis code, version 1.0.1*.
- **DOI**: https://doi.org/10.48436/nw34t-zt678
- **Associated article**: *Measurement-Driven Modeling of End-to-End Latency in an Indoor Private Standalone 5G Network*, Network 6(3), 78 (https://doi.org/10.3390/network6030078)
- **Source URL**: https://raw.githubusercontent.com/DrOsmanBodur/private-indoor-5g-latency/main/data/latency_trials_raw_210.csv
- **Dataset version**: `1.0.1`
- **Retrieved (UTC)**: `2026-12-27`
- **SHA-256**: `7F31B97B5020025F348BCE64FA8B1E77CC0F7152C80FE6A03EA933CA0AF87D6E`
- **Data license**: CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/)
- **Authors' analysis code license**: MIT (https://github.com/DrOsmanBodur/private-indoor-5g-latency)

## Transformations Applied in Robot Link Lab

1. All 210 rows (`Q1–Q7 × {1, 10, 50, 100, 200, 500} Mbps × trials 1–5`) are retained verbatim in the versioned CSV.
2. Rows flagged `valid_owd == 0` (3 rows: `Q1` at `50 Mbps`, trials 3, 4, and 5) are excluded before delay aggregation and physical plausibility checks, following the authors' dataset notes on clock offset and wraparound. No values are imputed or replaced.
3. For each of the 42 `(qIdx, target_Mbps)` cells, Robot Link Lab computes the unweighted mean of valid `latency_avg_ms`, the maximum valid `latency_max_ms`, the valid count (`n/5`), and the count of valid trials whose peak (`latency_max_ms`) exceeds `100 ms`.
4. For the optional fixed-delay follow-up simulation (`Q5` at `200 Mbps` and `500 Mbps`), the cell means (`15.2628 ms` and `35.6446 ms`) are rounded to the nearest integer millisecond (`15 ms` and `36 ms`) as explicit **Simulated** fixed-delay assumptions; the robot command model and injected faults are independent of the TU Wien measurement campaign.
