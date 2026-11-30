# 🌬️ NANO AIR — Intelligent Nanotechnology Environmental Monitoring Platform

[![Platform](https://img.shields.io/badge/Platform-ESP32%20WROOM--32-00f0ff?style=flat-square)](https://espressif.com)
[![Sensor](https://img.shields.io/badge/Sensor-MQ--135%20SnO2%20Nanocrystal-3b82f6?style=flat-square)](https://github.com)
[![Interface](https://img.shields.io/badge/UI-NANO%20AIR%20Glassmorphism-10b981?style=flat-square)](http://localhost:8080)
[![License](https://img.shields.io/badge/License-MIT-blueviolet?style=flat-square)](LICENSE)

> **TAGLINE:** *Nanotechnology Air & Gas Intelligence. Real-Time Solid-State Surface Physics.*

---

## 🔬 Nanoscale Solid-State Surface Physics Model

The **NANO AIR** platform interfaces an **ESP32** microcontroller with an **MQ-135** broad-spectrum gas and smoke sensor. The active chemical sensing element is composed of sintered **nanocrystalline Tin Dioxide ($SnO_2$) thin-film nanoparticles** ($D_g \approx 15\text{ nm}$).

### Governing Solid-State Equations:

1. **Space-Charge Depletion Width ($W_{dep}$):**
   $$W_{dep} = \sqrt{\frac{2 \varepsilon_0 \varepsilon_r V_s}{q N_d}}$$
   *In clean air, adsorbed oxygen adatoms ($O^-, O_2^-$) trap electrons from the conduction band, expanding the non-conductive depletion shell to $\sim 6.8\text{ nm}$. Under reducing gases or smoke, electrons are injected back, collapsing $W_{dep}$ and opening electron percolation channels.*

2. **Schottky Grain Boundary Barrier Potential ($V_s$):**
   $$V_s = V_{s0} + \left(\frac{k_B T}{q}\right) \ln\left(\frac{R_s}{R_0}\right)$$

3. **Quantum Percolation Electrical Conductivity ($G$):**
   $$G = G_0 \exp\left(-\frac{q V_s}{k_B T}\right)$$

4. **Surface Ion Adsorption Density ($N_t$):**
   $$N_t = N_d \cdot W_{dep}$$

---

## ⚡ Hardware Wiring & Safe 3.3V Pinout

> [!CAUTION]
> **ESP32 ADC Safety:** ESP32 GPIOs (including GPIO 34) cannot receive more than **3.3V**. Powering the sensor VCC from the **3.3V rail** guarantees the output voltage physically cannot exceed 3.3V, completely eliminating over-voltage risk without external resistors or multimeters.

| MQ-135 Sensor Pin | ESP32 Board Pin | Function |
| :--- | :--- | :--- |
| **GND** | **GND** | Common Ground |
| **VCC** | **3V3** | 3.3V Power Rail (Safe Mode) |
| **A0** (Analog Out) | **GPIO 34** | 12-Bit ADC Analog Input |
| **D0** (Digital Out) | *Unconnected* | Not required |

---

## 🚀 Key Features

* **Real-Time Telemetry Stream:** Live voltage ($V$), 12-bit ADC ($0 - 4095$), and sample rate.
* **Nanoscale Surface Readouts:** Live $W_{dep}$ (nm), Schottky barrier $V_s$ (meV), and surface carrier coverage ($\theta$ %).
* **3D Hardware Digital Twin:** Built with Three.js with 360° orbital rotation, pan, zoom, and interactive raycasted component inspection.
* **Persistent Historical Analytics:** SQLite-backed time-series engine with 1-hour, 24-hour, and 7-day query windows.
* **Smart Alert Engine:** Configurable thresholds with Web Audio API multi-tone alarm synthesis and persistent alert audit logging.
* **NANO AI Environmental Advisor:** Built-in context-aware heuristic intelligence engine explaining baseline drift, heater burn-in, and gas cross-sensitivity.
* **Dynamic USB Auto-Discovery:** Seamlessly reconnects whenever the ESP32 is plugged into any USB port.

---

## 📁 Repository Structure

```text
├── mq135_dashboard.py       # Full-stack NANO AIR IoT server & glassmorphic web UI
├── firmware/
│   └── NANO_AIR_ESP32.ino   # ESP32 firmware with embedded semiconductor physics solver
├── .gitignore               # Git ignore rules (SQLite db, logs, caches)
└── README.md                # Project documentation
```

---

## 💻 Quick Start

### 1. Upload Firmware
Open `firmware/NANO_AIR_ESP32.ino` in Arduino IDE, select **ESP32 Dev Module**, and flash to your board at **115200 baud**.

### 2. Launch NANO AIR Web Platform
```bash
python3 mq135_dashboard.py
```
Open **`http://localhost:8080`** in any modern web browser!

---

## 📜 License
MIT License. Created by [kingson-starboy](https://github.com/kingson-starboy).
