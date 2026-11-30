/*
  ====================================================================
  PROJECT: NANO AIR — Wireless Standalone Wi-Fi IoT Platform
  Hardware: ESP32-WROOM-32 + MQ-135 Nanocrystalline SnO2 Sensor
  Analog Input: GPIO 34 (ADC1_CHANNEL_6)
  
  WIRELESS OPERATION:
  - Broadcasts its own high-speed Wi-Fi network: "NANO-AIR"
  - Default Password: "password123"
  - Embedded Web Server: http://192.168.4.1
  - Streams full live dashboard + nanotech physics completely wirelessly!
  - No computer connection required after flashing (runs off any phone charger/power bank)
  ====================================================================
*/

#include <WiFi.h>
#include <WebServer.h>
#include <math.h>

const int MQ135_PIN = 34; // GPIO 34 analog input

// Wi-Fi Access Point Credentials
const char* ssid = "NANO-AIR";
const char* password = "password123";

WebServer server(80);

// Global Telemetry State
float currentVoltage = 0.14;
int currentAdc = 0;
float currentWdep = 6.82;
float currentVs = 648.5;
float currentNt = 4.85;
float currentTheta = 99.2;
bool smokeAlarm = false;
unsigned long lastSampleTime = 0;

// Embedded Compact Web Dashboard for Wireless Access
const char HTML_PAGE[] PROGMEM = R"rawliteral(
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>NANO AIR — Wireless IoT Platform</title>
  <script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
  <style>
    * { box-sizing: border-box; margin: 0; padding: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }
    body { background: #030712; color: #f8fafc; min-height: 100vh; padding: 1.5rem; display: flex; flex-direction: column; align-items: center; }
    .container { max-width: 900px; width: 100%; }
    
    #alarmBanner {
      display: none;
      background: #dc2626;
      color: white;
      text-align: center;
      padding: 1rem;
      border-radius: 12px;
      font-size: 1.25rem;
      font-weight: 800;
      letter-spacing: 0.05em;
      margin-bottom: 1.5rem;
      animation: flash 0.8s infinite alternate;
      box-shadow: 0 0 25px rgba(239, 68, 68, 0.7);
    }
    @keyframes flash { from { opacity: 0.8; } to { opacity: 1; } }

    header { text-align: center; margin-bottom: 1.5rem; }
    h1 { font-size: 2.2rem; font-weight: 800; background: linear-gradient(90deg, #f8fafc, #38bdf8); -webkit-background-clip: text; -webkit-text-fill-color: transparent; }
    p.sub { color: #94a3b8; font-size: 0.85rem; margin-top: 0.35rem; }
    .live-dot { height: 9px; width: 9px; background-color: #10b981; border-radius: 50%; display: inline-block; margin-right: 6px; box-shadow: 0 0 8px #10b981; }

    .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 1rem; margin-bottom: 1.5rem; }
    .card { background: rgba(15, 23, 42, 0.85); border: 1px solid rgba(56, 189, 248, 0.16); border-radius: 12px; padding: 1.25rem; text-align: center; }
    .card h3 { color: #94a3b8; font-size: 0.78rem; text-transform: uppercase; letter-spacing: 0.05em; margin-bottom: 0.4rem; }
    .val { font-size: 2.2rem; font-weight: 800; font-family: monospace; color: #f8fafc; }
    .unit { font-size: 0.95rem; font-weight: 500; color: #64748b; margin-left: 0.2rem; }

    .chart-panel { background: rgba(15, 23, 42, 0.85); border: 1px solid rgba(56, 189, 248, 0.16); border-radius: 12px; padding: 1.25rem; margin-bottom: 1.5rem; }
    .badge { display: inline-block; padding: 0.35rem 1rem; border-radius: 9999px; font-weight: 700; font-size: 0.9rem; margin-top: 0.5rem; }
  </style>
</head>
<body>
  <div class="container">
    <div id="alarmBanner">🚨 EMERGENCY WARNING: SMOKE / HIGH GAS DETECTED! 🚨</div>

    <header>
      <h1>NANO AIR WIRELESS</h1>
      <p class="sub"><span class="live-dot"></span> Direct ESP32 Wi-Fi Hotspot &bull; 192.168.4.1 &bull; Safe 3.3V Mode</p>
      <div id="statusBadge" class="badge" style="background: rgba(16, 185, 129, 0.2); color: #10b981; border: 1px solid #10b981;">Clean Atmosphere</div>
    </header>

    <div class="grid">
      <div class="card">
        <h3>Sensor Voltage</h3>
        <div class="val" id="voltageVal">0.14<span class="unit">V</span></div>
      </div>
      <div class="card">
        <h3>Raw ADC (12-Bit)</h3>
        <div class="val" id="adcVal">0<span class="unit">/ 4095</span></div>
      </div>
      <div class="card">
        <h3>Depletion (W_dep)</h3>
        <div class="val" id="wdepVal" style="color: #00f0ff;">6.82<span class="unit">nm</span></div>
      </div>
      <div class="card">
        <h3>Grain Barrier (V_s)</h3>
        <div class="val" id="vsVal" style="color: #38bdf8;">648<span class="unit">meV</span></div>
      </div>
    </div>

    <div class="chart-panel">
      <h3 style="color: #94a3b8; font-size: 0.85rem; text-transform: uppercase; margin-bottom: 0.75rem;">Real-time Wireless Telemetry Stream</h3>
      <canvas id="airChart" height="90"></canvas>
    </div>
  </div>

  <script>
    const ctx = document.getElementById('airChart').getContext('2d');
    const chart = new Chart(ctx, {
      type: 'line',
      data: {
        labels: [],
        datasets: [{
          label: 'Voltage (V)',
          data: [],
          borderColor: '#00f0ff',
          backgroundColor: 'rgba(0, 240, 255, 0.08)',
          fill: true,
          tension: 0.35
        }]
      },
      options: {
        responsive: true,
        scales: {
          y: { min: 0, max: 3.3, grid: { color: 'rgba(56, 189, 248, 0.1)' }, ticks: { color: '#94a3b8' } },
          x: { grid: { color: 'rgba(56, 189, 248, 0.05)' }, ticks: { color: '#64748b', maxTicksLimit: 10 } }
        },
        plugins: { legend: { display: false } }
      }
    });

    let history = [];
    async function fetchData() {
      try {
        const res = await fetch('/api/telemetry');
        const data = await res.json();
        
        document.getElementById('voltageVal').innerHTML = data.voltage.toFixed(2) + '<span class="unit">V</span>';
        document.getElementById('adcVal').innerHTML = data.adc + '<span class="unit">/ 4095</span>';
        document.getElementById('wdepVal').innerHTML = data.nano_wdep.toFixed(2) + '<span class="unit">nm</span>';
        document.getElementById('vsVal').innerHTML = data.nano_vs.toFixed(0) + '<span class="unit">meV</span>';
        
        const badge = document.getElementById('statusBadge');
        badge.innerText = data.status;
        badge.style.color = data.color;
        badge.style.borderColor = data.color;
        badge.style.background = data.color + '22';

        const banner = document.getElementById('alarmBanner');
        banner.style.display = data.smoke_alarm ? 'block' : 'none';

        const timeStr = new Date().toLocaleTimeString();
        history.push({ time: timeStr, voltage: data.voltage });
        if (history.length > 30) history.shift();

        chart.data.labels = history.map(h => h.time);
        chart.data.datasets[0].data = history.map(h => h.voltage);
        chart.data.datasets[0].borderColor = data.smoke_alarm ? '#ef4444' : '#00f0ff';
        chart.update('none');
      } catch (e) {}
    }

    setInterval(fetchData, 800);
    fetchData();
  </script>
</body>
</html>
)rawliteral";

void handleRoot() {
  server.send(200, "text/html", HTML_PAGE);
}

void handleTelemetry() {
  String json = "{";
  json += "\"voltage\":" + String(currentVoltage, 2) + ",";
  json += "\"adc\":" + String(currentAdc) + ",";
  json += "\"nano_wdep\":" + String(currentWdep, 2) + ",";
  json += "\"nano_vs\":" + String(currentVs, 1) + ",";
  json += "\"nano_nt\":" + String(currentNt, 2) + ",";
  json += "\"nano_theta\":" + String(currentTheta, 1) + ",";
  json += "\"smoke_alarm\":" + String(smokeAlarm ? "true" : "false") + ",";
  json += "\"status\":\"" + String(smokeAlarm ? "CRITICAL SMOKE DETECTED" : (currentVoltage > 0.9 ? "Moderate Gas" : "Clean Atmosphere")) + "\",";
  json += "\"color\":\"" + String(smokeAlarm ? "#ef4444" : (currentVoltage > 0.9 ? "#f59e0b" : "#10b981")) + "\"";
  json += "}";
  server.sendHeader("Access-Control-Allow-Origin", "*");
  server.send(200, "application/json", json);
}

void setup() {
  Serial.begin(115200);
  delay(1000);
  
  analogSetAttenuation(ADC_11db);

  Serial.println("\n[NANO AIR] Initializing Wireless Access Point...");
  WiFi.mode(WIFI_AP);
  WiFi.softAP(ssid, password);

  IPAddress IP = WiFi.softAPIP();
  Serial.print("[NANO AIR] Wi-Fi Hotspot Started: ");
  Serial.println(ssid);
  Serial.print("[NANO AIR] Web Server IP Address: ");
  Serial.println(IP);

  server.on("/", handleRoot);
  server.on("/api/telemetry", handleTelemetry);
  server.begin();
  Serial.println("[NANO AIR] HTTP Server Started on Port 80");
}

void loop() {
  server.handleClient();

  unsigned long now = millis();
  if (now - lastSampleTime >= 800) {
    lastSampleTime = now;

    currentAdc = analogRead(MQ135_PIN);
    int milliVolts = analogReadMilliVolts(MQ135_PIN);
    currentVoltage = milliVolts / 1000.0;

    smokeAlarm = (currentVoltage >= 1.40);

    // Nanoscale Poisson & Schottky Band Equations
    float v_meas = max(0.05f, min(3.25f, currentVoltage));
    float rs = 10.0f * (3.3f - v_meas) / v_meas;
    float rs_ratio = max(0.01f, min(2.0f, rs / 200.0f));
    float vs_ev = max(0.08f, min(0.85f, 0.65f + 0.0494f * log(rs_ratio)));
    currentVs = vs_ev * 1000.0f;
    float w_m = sqrt((2.0f * 8.854e-12f * 12.5f * vs_ev) / (1.602e-19f * 1.0e24f));
    currentWdep = w_m * 1.0e9f;
    currentNt = (1.0e18f * w_m * 100.0f) / 1.0e11f;
    currentTheta = min(100.0f, max(5.0f, (currentVs / 650.0f) * 100.0f));

    // Print to Serial as well
    Serial.print("Raw ADC Value: ");
    Serial.print(currentAdc);
    Serial.print(" / 4095  |  Voltage: ");
    Serial.print(currentVoltage, 2);
    Serial.print(" V  |  Nano_Wdep: ");
    Serial.print(currentWdep, 2);
    Serial.println(" nm");
  }
}
