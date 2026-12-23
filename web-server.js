'use strict';

const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');

const PORT = 3000;
const WORLD_ID = 'default';
const DATA_DIR = path.join(__dirname, 'runs', 'bot-data', WORLD_ID);

function readBotData() {
  try {
    const files = {
      survival: path.join(DATA_DIR, '127_0_0_1-31415-Starlord-survival.json'),
      memory: path.join(DATA_DIR, '127_0_0_1-31415-Starlord-memory.json'),
      world: path.join(DATA_DIR, '127_0_0_1-31415-Starlord-world.json')
    };

    const data = {
      inventory: [],
      achievements: [],
      currentGoal: 'Unknown',
      health: 20,
      food: 20,
      position: { x: 0, y: 0, z: 0 },
      dimension: 'overworld'
    };

    // Читаем последний файл decisions.jsonl для получения текущего состояния
    const runsDir = path.join(__dirname, 'runs');
    const runFolders = fs.readdirSync(runsDir)
      .filter(f => f.match(/^\d{4}-\d{2}-\d{2}T/))
      .sort()
      .reverse();

    if (runFolders.length > 0) {
      const latestRun = path.join(runsDir, runFolders[0]);
      const decisionsFile = path.join(latestRun, 'decisions.jsonl');

      if (fs.existsSync(decisionsFile)) {
        const lines = fs.readFileSync(decisionsFile, 'utf-8').trim().split('\n');
        const lastLines = lines.slice(-10); // Последние 10 записей

        // Ищем последнее состояние с инвентарем
        for (let i = lastLines.length - 1; i >= 0; i--) {
          try {
            const record = JSON.parse(lastLines[i]);

            if (record.event === 'step' && record.items) {
              data.inventory = record.items;
              data.position = record.position || data.position;
              data.health = record.health || data.health;

              // Определяем текущую цель
              if (record.step && record.step.action) {
                data.currentGoal = record.step.action.replace(/_/g, ' ');
              }
            }

            if (record.event === 'decision' && record.state) {
              if (record.state.inventory) {
                const inv = record.state.inventory;
                data.inventory = Object.entries(inv).map(([name, count]) => ({
                  name,
                  count
                }));
              }

              if (record.state.playerRequest) {
                data.currentGoal = record.state.playerRequest;
              }

              if (record.state.position) {
                data.position = record.state.position;
              }

              if (record.state.health !== undefined) {
                data.health = record.state.health;
              }

              if (record.state.food !== undefined) {
                data.food = record.state.food;
              }

              if (record.state.dimension) {
                data.dimension = record.state.dimension;
              }

              if (record.state.runClock && record.state.runClock.reached) {
                data.achievements = Object.keys(record.state.runClock.reached);
              }
            }
          } catch (e) {
            // Пропускаем некорректные строки
          }
        }

        // Читаем summary.json если есть
        const summaryFile = path.join(latestRun, 'summary.json');
        if (fs.existsSync(summaryFile)) {
          const summary = JSON.parse(fs.readFileSync(summaryFile, 'utf-8'));
          if (summary.items) {
            data.inventory = summary.items;
          }
          if (summary.stop) {
            data.achievements.push(`Status: ${summary.stop}`);
          }
        }
      }
    }

    return data;
  } catch (error) {
    console.error('Error reading bot data:', error);
    return {
      inventory: [],
      achievements: ['Error loading data'],
      currentGoal: 'Error',
      health: 0,
      food: 0,
      position: { x: 0, y: 0, z: 0 },
      dimension: 'unknown'
    };
  }
}

const server = http.createServer((req, res) => {
  if (req.url === '/') {
    res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
    res.end(`
<!DOCTYPE html>
<html lang="ru">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Starlord Bot - Dashboard</title>
  <style>
    * {
      margin: 0;
      padding: 0;
      box-sizing: border-box;
    }
    body {
      font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif;
      background: linear-gradient(135deg, #1e3c72 0%, #2a5298 100%);
      color: #fff;
      padding: 20px;
      min-height: 100vh;
    }
    .container {
      max-width: 1200px;
      margin: 0 auto;
    }
    h1 {
      text-align: center;
      margin-bottom: 30px;
      font-size: 2.5em;
      text-shadow: 2px 2px 4px rgba(0,0,0,0.3);
    }
    .dashboard {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(350px, 1fr));
      gap: 20px;
    }
    .card {
      background: rgba(255, 255, 255, 0.1);
      backdrop-filter: blur(10px);
      border-radius: 15px;
      padding: 25px;
      box-shadow: 0 8px 32px rgba(0,0,0,0.3);
      border: 1px solid rgba(255, 255, 255, 0.18);
    }
    .card h2 {
      margin-bottom: 20px;
      font-size: 1.5em;
      border-bottom: 2px solid rgba(255, 255, 255, 0.3);
      padding-bottom: 10px;
    }
    .stats {
      display: flex;
      justify-content: space-around;
      margin-top: 15px;
    }
    .stat {
      text-align: center;
    }
    .stat-value {
      font-size: 2em;
      font-weight: bold;
      color: #4CAF50;
    }
    .stat-label {
      font-size: 0.9em;
      opacity: 0.8;
      margin-top: 5px;
    }
    .inventory-grid {
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(120px, 1fr));
      gap: 10px;
      margin-top: 15px;
    }
    .inventory-item {
      background: rgba(0, 0, 0, 0.3);
      padding: 15px;
      border-radius: 8px;
      text-align: center;
      transition: transform 0.2s;
    }
    .inventory-item:hover {
      transform: translateY(-5px);
      background: rgba(0, 0, 0, 0.5);
    }
    .item-name {
      font-size: 0.9em;
      margin-bottom: 5px;
      word-wrap: break-word;
    }
    .item-count {
      font-size: 1.3em;
      font-weight: bold;
      color: #FFD700;
    }
    .goal-text {
      font-size: 1.3em;
      text-align: center;
      padding: 20px;
      background: rgba(76, 175, 80, 0.2);
      border-radius: 10px;
      margin-top: 10px;
      border-left: 5px solid #4CAF50;
    }
    .achievements-list {
      list-style: none;
      margin-top: 15px;
    }
    .achievements-list li {
      padding: 12px;
      margin-bottom: 8px;
      background: rgba(255, 215, 0, 0.1);
      border-radius: 8px;
      border-left: 4px solid #FFD700;
      transition: all 0.2s;
    }
    .achievements-list li:hover {
      background: rgba(255, 215, 0, 0.2);
      transform: translateX(5px);
    }
    .position {
      display: flex;
      justify-content: space-around;
      margin-top: 15px;
      font-family: 'Courier New', monospace;
      font-size: 1.1em;
    }
    .refresh-btn {
      position: fixed;
      bottom: 30px;
      right: 30px;
      background: #4CAF50;
      color: white;
      border: none;
      padding: 15px 30px;
      border-radius: 50px;
      font-size: 1em;
      cursor: pointer;
      box-shadow: 0 4px 15px rgba(0,0,0,0.3);
      transition: all 0.3s;
    }
    .refresh-btn:hover {
      background: #45a049;
      transform: scale(1.05);
    }
    .empty-state {
      text-align: center;
      padding: 30px;
      opacity: 0.6;
      font-style: italic;
    }
  </style>
</head>
<body>
  <div class="container">
    <h1>🤖 Starlord Bot Dashboard</h1>

    <div class="dashboard">
      <div class="card">
        <h2>📊 Статистика</h2>
        <div class="stats">
          <div class="stat">
            <div class="stat-value" id="health">--</div>
            <div class="stat-label">❤️ Здоровье</div>
          </div>
          <div class="stat">
            <div class="stat-value" id="food">--</div>
            <div class="stat-label">🍖 Голод</div>
          </div>
        </div>
        <div class="position">
          <div>X: <span id="pos-x">0</span></div>
          <div>Y: <span id="pos-y">0</span></div>
          <div>Z: <span id="pos-z">0</span></div>
        </div>
        <div style="text-align: center; margin-top: 15px; opacity: 0.8;">
          📍 <span id="dimension">Overworld</span>
        </div>
      </div>

      <div class="card">
        <h2>🎯 Текущая цель</h2>
        <div class="goal-text" id="current-goal">Загрузка...</div>
      </div>

      <div class="card" style="grid-column: 1 / -1;">
        <h2>🎒 Инвентарь</h2>
        <div class="inventory-grid" id="inventory">
          <div class="empty-state">Инвентарь пуст или загружается...</div>
        </div>
      </div>

      <div class="card" style="grid-column: 1 / -1;">
        <h2>🏆 Достижения</h2>
        <ul class="achievements-list" id="achievements">
          <li class="empty-state">Нет достижений или загружается...</li>
        </ul>
      </div>
    </div>

    <button class="refresh-btn" onclick="loadData()">🔄 Обновить</button>
  </div>

  <script>
    async function loadData() {
      try {
        const response = await fetch('/api/bot-status');
        const data = await response.json();

        document.getElementById('health').textContent = data.health || '--';
        document.getElementById('food').textContent = data.food || '--';
        document.getElementById('pos-x').textContent = Math.round(data.position?.x || 0);
        document.getElementById('pos-y').textContent = Math.round(data.position?.y || 0);
        document.getElementById('pos-z').textContent = Math.round(data.position?.z || 0);
        document.getElementById('dimension').textContent = data.dimension || 'Unknown';
        document.getElementById('current-goal').textContent = data.currentGoal || 'Нет активной цели';

        const inventoryEl = document.getElementById('inventory');
        if (data.inventory && data.inventory.length > 0) {
          inventoryEl.innerHTML = data.inventory.map(item => \`
            <div class="inventory-item">
              <div class="item-name">\${item.name.replace(/_/g, ' ')}</div>
              <div class="item-count">×\${item.count}</div>
            </div>
          \`).join('');
        } else {
          inventoryEl.innerHTML = '<div class="empty-state">Инвентарь пуст</div>';
        }

        const achievementsEl = document.getElementById('achievements');
        if (data.achievements && data.achievements.length > 0) {
          achievementsEl.innerHTML = data.achievements.map(achievement => \`
            <li>\${achievement}</li>
          \`).join('');
        } else {
          achievementsEl.innerHTML = '<li class="empty-state">Пока нет достижений</li>';
        }
      } catch (error) {
        console.error('Error loading data:', error);
      }
    }

    loadData();
    setInterval(loadData, 5000);
  </script>
</body>
</html>
    `);
  } else if (req.url === '/api/bot-status') {
    res.writeHead(200, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify(readBotData()));
  } else {
    res.writeHead(404, { 'Content-Type': 'text/plain' });
    res.end('Not Found');
  }
});

server.listen(PORT, () => {
  console.log(`Веб-интерфейс запущен на http://localhost:${PORT}`);
  console.log(`Нажми Ctrl+C для остановки`);
});
