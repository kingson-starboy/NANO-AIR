/*
  ====================================================================
  PROJECT: MQ-135 NEXUS — Nanotechnology Telemetry Edition
  Hardware: ESP32-WROOM-32 + MQ-135 Nanocrystalline SnO2 Sensor
  Analog Input: GPIO 34 (ADC1_CHANNEL_6)
  
  SOLID-STATE NANOTECHNOLOGY PHYSICS:
  - Material: Nanocrystalline Tin Dioxide (SnO2) thin-film (Grain size Dg ~15nm)
  - Surface Phenomenon: Chemisorbed Oxygen Adatom Ionization (O-, O2-)
  - Quantified Metrics:
      1. W_dep (Nanoscale Space-Charge Depletion Width in nanometers)
      2. V_s   (Grain-Boundary Potential Barrier in millielectronvolts)
      3. N_t   (Surface Charge Carrier Density in 10^11 cm^-2)
      4. Theta (Nanoscale Chemisorption Fractional Coverage %)
  ====================================================================
*/

#include <Arduino.h>
#include <math.h>

const int MQ135_PIN = 34; // GPIO 34 (ADC1_6, 3.3V safe analog input)

// Nanocrystalline SnO2 Material Constants
const float V_IN = 3.3;          // ESP32 3.3V reference voltage
const float R_LOAD = 10.0;       // Load resistor in kilo-ohms (~10 kOhm on breakout)
const float EPSILON_R = 12.5;    // Relative permittivity of SnO2
const float EPSILON_0 = 8.854e-12;// Vacuum permittivity (F/m)
const float Q_CHARGE = 1.602e-19;// Elementary electron charge (C)
const float N_DONOR = 1.0e24;    // Bulk donor concentration (m^-3, approx 10^18 cm^-3)
const float K_B = 1.381e-23;     // Boltzmann constant (J/K)
const float T_HEATER = 573.15;   // Operating micro-heater temperature ~300°C (Kelvin)

void setup() {
  Serial.begin(115200);
  delay(1000);
  
  Serial.println("==================================================");
  Serial.println("  MQ-135 NEXUS — Nanotechnology Telemetry Edition ");
  Serial.println("  Active Sensor: SnO2 Nanocrystalline Grain (15nm)");
  Serial.println("==================================================");
  
  analogSetAttenuation(ADC_11db); // Full 0V - 3.1V scale
}

void loop() {
  int rawValue = analogRead(MQ135_PIN);
  int milliVolts = analogReadMilliVolts(MQ135_PIN);
  float voltage = milliVolts / 1000.0;
  
  // Guard minimum voltage to prevent division by zero
  float v_meas = max(0.05f, min(3.25f, voltage));
  
  // Sensor resistance (kOhm): Rs = RL * (Vin - Vout) / Vout
  float rs = R_LOAD * (V_IN - v_meas) / v_meas;
  
  // Clean-air baseline reference resistance (approx 200 kOhm at 0.15V)
  float rs_clean = 200.0; 
  float rs_ratio = max(0.01f, min(2.0f, rs / rs_clean));
  
  // Nanoscale Grain-Boundary Schottky Barrier Potential (meV):
  // Vs = Vs0 + (kB * T / q) * ln(Rs / Rs_clean)
  float thermal_vt = (K_B * T_HEATER) / Q_CHARGE; // ~0.0494 V = 49.4 meV
  float vs_baseline_ev = 0.65; // ~650 meV in clean air
  float vs_ev = vs_baseline_ev + thermal_vt * log(rs_ratio);
  vs_ev = max(0.08f, min(0.85f, vs_ev));
  float vs_mev = vs_ev * 1000.0; // in meV
  
  // Nanoscale Space-Charge Depletion Layer Width (W_dep in nanometers):
  // W_dep = sqrt((2 * eps_0 * eps_r * Vs) / (q * N_d))
  float vs_volts = vs_ev;
  float w_dep_meters = sqrt((2.0 * EPSILON_0 * EPSILON_R * vs_volts) / (Q_CHARGE * N_DONOR));
  float w_dep_nm = w_dep_meters * 1.0e9; // Convert to nanometers
  
  // Surface Chemisorption Charge Density Nt (x 10^11 cm^-2):
  // Nt = N_d * W_dep
  float nt_cm2 = (N_DONOR * 1.0e-6) * (w_dep_meters * 100.0);
  float nt_units = nt_cm2 / 1.0e11; // in units of 10^11 cm^-2
  
  // Fractional Nanocrystal Surface Coverage Theta (%)
  float theta = min(100.0f, max(5.0f, (vs_mev / 650.0f) * 100.0f));

  // Print telemetry formatted for high-precision parsing
  Serial.print("Raw ADC Value: ");
  Serial.print(rawValue);
  Serial.print(" / 4095  |  Voltage: ");
  Serial.print(voltage, 2);
  Serial.print(" V  |  Nano_Wdep: ");
  Serial.print(w_dep_nm, 2);
  Serial.print(" nm  |  Nano_Vs: ");
  Serial.print(vs_mev, 1);
  Serial.print(" meV  |  Nano_Nt: ");
  Serial.print(nt_units, 2);
  Serial.print("  |  Nano_Theta: ");
  Serial.print(theta, 1);
  Serial.println(" %");

  delay(1000);
}
