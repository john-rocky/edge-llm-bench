# Mac: Apple M5 Max

The Mac of the first screen. The tables of the [M4 Max](mac-m4-max.md) stay on the page. Two Macs never share an order or a line of history.

| Field | Value |
|-------|-------|
| Chip | Apple M5 Max (Mac Studio, `Mac17,14`) |
| GPU cores | 40 (`system_profiler SPDisplaysDataType`; the 18-core CPU / 40-core GPU chip) |
| Neural Engine | 16-core ANE |
| RAM | 64 GB unified |
| Memory bandwidth ceiling | 614 GB/s: Apple, Mac Studio (M5 Max or M5 Ultra) Tech Specs (support.apple.com/en-us/128107) for the 40-core GPU chip; the 32-core GPU chip is 460 GB/s. Registry: `devices/memory-bandwidth.json` |
| macOS version tested | macOS 27.3.1 |
| Storage class | internal SSD |

## Results

What is measured on it: [`results/summary/README.md`](../results/summary/README.md#which-runtime-is-measured-on-which-device). Its runs are the rows with `Mac17,14` in the column `device` of `results/summary/device-runs.csv`.
