"""
ui.agent_arena
==============
Component HTML/SVG/JS trực quan hóa các Agent di chuyển và giao tiếp với nhau theo thời gian thực.
"""

import json
from typing import Any, Dict, List, Optional


AGENT_META = {
    "planner": {
        "name": "Planner",
        "role": "GraphRAG & Kiến trúc",
        "icon": "📐",
        "color": "#38bdf8",
        "home": {"x": 14, "y": 24},
        "active": {"x": 22, "y": 32},
    },
    "coder": {
        "name": "Coder",
        "role": "Sinh & Sửa mã nguồn",
        "icon": "💻",
        "color": "#a78bfa",
        "home": {"x": 42, "y": 20},
        "active": {"x": 44, "y": 30},
    },
    "tester": {
        "name": "Tester",
        "role": "Sinh Test Harness",
        "icon": "🧪",
        "color": "#34d399",
        "home": {"x": 72, "y": 22},
        "active": {"x": 66, "y": 32},
    },
    "sandbox": {
        "name": "Sandbox",
        "role": "Biên dịch & Thực thi",
        "icon": "⚙️",
        "color": "#fbbf24",
        "home": {"x": 72, "y": 76},
        "active": {"x": 64, "y": 66},
    },
    "reviewer": {
        "name": "Reviewer",
        "role": "Thẩm định & Phân lỗi",
        "icon": "⚖️",
        "color": "#fb7185",
        "home": {"x": 28, "y": 76},
        "active": {"x": 36, "y": 66},
    },
    "coordinator": {
        "name": "Coordinator",
        "role": "Shared Memory Hub",
        "icon": "🧠",
        "color": "#60a5fa",
        "home": {"x": 50, "y": 50},
        "active": {"x": 50, "y": 50},
    },
}


def render_agent_arena_html(
    agent_states: Dict[str, Dict[str, Any]],
    latest_comm: Optional[Dict[str, Any]] = None,
    comm_history: Optional[List[Dict[str, Any]]] = None,
    current_cycle: int = 0,
    max_cycles: int = 5,
    is_running: bool = False,
    run_summary: Optional[Dict[str, Any]] = None,
) -> str:
    """Tạo HTML/CSS/JS cho sân khấu Agent di chuyển & giao tiếp."""
    payload = {
        "meta": AGENT_META,
        "states": agent_states,
        "latestComm": latest_comm,
        "commHistory": (comm_history or [])[-6:],
        "cycle": current_cycle,
        "maxCycles": max_cycles,
        "isRunning": is_running,
        "runSummary": run_summary,
    }
    data_json = json.dumps(payload, ensure_ascii=False)

    return f"""<!DOCTYPE html>
<html lang="vi">
<head>
<meta charset="utf-8" />
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; font-family: 'Segoe UI', system-ui, -apple-system, sans-serif; }}
  body {{
    background: transparent;
    color: #e2e8f0;
    overflow: hidden;
  }}
  .arena-wrap {{
    position: relative;
    width: 100%;
    height: 410px;
    border-radius: 16px;
    background: radial-gradient(circle at 50% 45%, rgba(30, 41, 59, 0.95) 0%, rgba(15, 23, 42, 0.98) 70%, #090d16 100%);
    border: 1px solid rgba(148, 163, 184, 0.18);
    box-shadow: 0 12px 32px rgba(0, 0, 0, 0.45), inset 0 1px 0 rgba(255, 255, 255, 0.06);
    overflow: hidden;
  }}
  .grid-bg {{
    position: absolute;
    inset: 0;
    background-image:
      linear-gradient(rgba(148, 163, 184, 0.05) 1px, transparent 1px),
      linear-gradient(90deg, rgba(148, 163, 184, 0.05) 1px, transparent 1px);
    background-size: 32px 32px;
    pointer-events: none;
  }}
  .hud-top {{
    position: absolute;
    top: 12px;
    left: 16px;
    right: 16px;
    display: flex;
    justify-content: space-between;
    align-items: center;
    z-index: 20;
    pointer-events: none;
  }}
  .hud-pill {{
    display: inline-flex;
    align-items: center;
    gap: 8px;
    padding: 6px 12px;
    border-radius: 999px;
    background: rgba(15, 23, 42, 0.8);
    border: 1px solid rgba(148, 163, 184, 0.22);
    backdrop-filter: blur(8px);
    font-size: 12px;
    font-weight: 600;
    color: #cbd5e1;
  }}
  .dot-live {{
    width: 8px;
    height: 8px;
    border-radius: 50%;
    background: #64748b;
  }}
  .dot-live.running {{
    background: #22c55e;
    box-shadow: 0 0 10px #22c55e;
    animation: pulseDot 1.2s infinite;
  }}
  @keyframes pulseDot {{
    0%, 100% {{ transform: scale(1); opacity: 1; }}
    50% {{ transform: scale(1.45); opacity: 0.65; }}
  }}

  svg.comm-layer {{
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
    z-index: 5;
    pointer-events: none;
  }}

  .agent-node {{
    position: absolute;
    transform: translate(-50%, -50%);
    width: 148px;
    padding: 10px 12px;
    border-radius: 14px;
    background: rgba(15, 23, 42, 0.88);
    border: 1.5px solid rgba(148, 163, 184, 0.22);
    backdrop-filter: blur(10px);
    z-index: 10;
    transition: left 0.85s cubic-bezier(0.22, 1, 0.36, 1),
                top 0.85s cubic-bezier(0.22, 1, 0.36, 1),
                transform 0.45s ease,
                border-color 0.35s ease,
                box-shadow 0.35s ease;
    text-align: center;
  }}
  .agent-node.hub {{
    width: 136px;
    border-radius: 999px;
    padding: 10px 14px;
    background: rgba(30, 58, 138, 0.28);
    border-color: rgba(96, 165, 250, 0.35);
  }}
  .agent-node.working {{
    transform: translate(-50%, -50%) scale(1.08);
    z-index: 15;
  }}
  .agent-node.communicating {{
    transform: translate(-50%, -50%) scale(1.06);
    z-index: 14;
  }}
  .agent-header {{
    display: flex;
    align-items: center;
    justify-content: center;
    gap: 6px;
    margin-bottom: 3px;
  }}
  .agent-icon {{
    font-size: 18px;
    line-height: 1;
  }}
  .agent-name {{
    font-size: 13px;
    font-weight: 700;
    letter-spacing: 0.2px;
  }}
  .agent-role {{
    font-size: 10.5px;
    color: #94a3b8;
    margin-bottom: 6px;
  }}
  .agent-badge {{
    display: inline-block;
    max-width: 100%;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    padding: 2px 8px;
    border-radius: 999px;
    font-size: 10.5px;
    font-weight: 600;
    background: rgba(51, 65, 85, 0.65);
    color: #cbd5e1;
  }}
  .agent-badge.working {{
    background: rgba(56, 189, 248, 0.2);
    color: #7dd3fc;
  }}
  .agent-badge.done {{
    background: rgba(34, 197, 94, 0.18);
    color: #86efac;
  }}
  .agent-badge.error {{
    background: rgba(244, 63, 94, 0.2);
    color: #fda4af;
  }}
  .agent-tool-pill {{
    display: inline-block;
    margin-top: 4px;
    padding: 2px 7px;
    border-radius: 6px;
    font-size: 10px;
    font-weight: 600;
    background: rgba(251, 191, 36, 0.18);
    border: 1px solid rgba(251, 191, 36, 0.45);
    color: #fde68a;
    max-width: 100%;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }}

  .comm-banner {{
    position: absolute;
    bottom: 12px;
    left: 50%;
    transform: translateX(-50%);
    z-index: 20;
    max-width: 86%;
    padding: 7px 16px;
    border-radius: 999px;
    background: rgba(15, 23, 42, 0.9);
    border: 1px solid rgba(96, 165, 250, 0.35);
    box-shadow: 0 6px 20px rgba(0, 0, 0, 0.4);
    font-size: 12px;
    color: #e2e8f0;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }}
  .comm-banner strong {{
    color: #7dd3fc;
  }}
</style>
</head>
<body>
<div class="arena-wrap" id="arena">
  <div class="grid-bg"></div>
  <div class="hud-top">
    <div class="hud-pill">
      <span class="dot-live" id="liveDot"></span>
      <span id="liveLabel">Sẵn sàng</span>
    </div>
    <div class="hud-pill" id="cyclePill">Vòng: 0 / 5</div>
  </div>

  <svg class="comm-layer" id="commSvg" viewBox="0 0 1000 410" preserveAspectRatio="none">
    <defs>
      <filter id="glow" x="-40%" y="-40%" width="180%" height="180%">
        <feGaussianBlur stdDeviation="3.5" result="blur" />
        <feMerge>
          <feMergeNode in="blur" />
          <feMergeNode in="SourceGraphic" />
        </feMerge>
      </filter>
      <marker id="arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
        <path d="M 0 1 L 10 5 L 0 9 z" fill="#38bdf8" />
      </marker>
    </defs>
    <g id="baseRoutes"></g>
    <g id="activeRoute"></g>
    <g id="packetLayer"></g>
  </svg>

  <div id="nodesLayer"></div>
  <div class="comm-banner" id="commBanner">Chờ khởi chạy quy trình Multi-Agent...</div>
</div>

<script>
  const DATA = {data_json};
  const nodesLayer = document.getElementById("nodesLayer");
  const baseRoutes = document.getElementById("baseRoutes");
  const activeRoute = document.getElementById("activeRoute");
  const packetLayer = document.getElementById("packetLayer");
  const liveDot = document.getElementById("liveDot");
  const liveLabel = document.getElementById("liveLabel");
  const cyclePill = document.getElementById("cyclePill");
  const commBanner = document.getElementById("commBanner");

  if (DATA.isRunning) {{
    liveDot.classList.add("running");
    liveLabel.textContent = "Đang thực thi trực tiếp";
  }} else if (DATA.runSummary) {{
    if (DATA.runSummary.success) {{
      liveDot.style.background = "#22c55e";
      liveLabel.textContent = "🎉 Hoàn tất thành công";
    }} else {{
      liveDot.style.background = "#f43f5e";
      liveLabel.textContent = "🏁 Đã kết thúc (Đạt ngưỡng vòng)";
    }}
  }} else {{
    liveLabel.textContent = DATA.latestComm ? "Đã tạm dừng" : "Sẵn sàng";
  }}
  cyclePill.textContent = `Vòng: ${{DATA.cycle}} / ${{DATA.maxCycles}}`;

  const stateMap = DATA.states || {{}};
  const latest = DATA.latestComm;
  const activeFrom = latest ? latest.from_agent : null;
  const activeTo = latest ? latest.to_agent : null;

  function getPos(agentId) {{
    const m = DATA.meta[agentId];
    const st = stateMap[agentId] || {{}};
    const isActive = st.state === "working" || agentId === activeFrom || agentId === activeTo;
    return isActive ? m.active : m.home;
  }}

  // Render static faint topology edges
  const basePairs = [
    ["planner", "coder"],
    ["coder", "tester"],
    ["tester", "sandbox"],
    ["sandbox", "reviewer"],
    ["reviewer", "coder"],
    ["reviewer", "tester"],
    ["reviewer", "planner"],
    ["coordinator", "planner"],
    ["coordinator", "coder"],
    ["coordinator", "tester"],
    ["coordinator", "reviewer"],
  ];

  basePairs.forEach(([a, b]) => {{
    const p1 = getPos(a);
    const p2 = getPos(b);
    const x1 = p1.x * 10, y1 = p1.y * 4.1;
    const x2 = p2.x * 10, y2 = p2.y * 4.1;
    const line = document.createElementNS("http://www.w3.org/2000/svg", "line");
    line.setAttribute("x1", x1);
    line.setAttribute("y1", y1);
    line.setAttribute("x2", x2);
    line.setAttribute("y2", y2);
    line.setAttribute("stroke", "rgba(148, 163, 184, 0.14)");
    line.setAttribute("stroke-width", "1.5");
    line.setAttribute("stroke-dasharray", "5 5");
    baseRoutes.appendChild(line);
  }});

  // Render Agent Nodes
  Object.entries(DATA.meta).forEach(([id, meta]) => {{
    const st = stateMap[id] || {{ state: "idle", label: "Chờ lệnh" }};
    const pos = getPos(id);
    const node = document.createElement("div");
    const isWorking = st.state === "working";
    const isComm = id === activeFrom || id === activeTo;
    node.className = "agent-node" + (id === "coordinator" ? " hub" : "") + (isWorking ? " working" : "") + (isComm ? " communicating" : "");
    node.style.left = pos.x + "%";
    node.style.top = pos.y + "%";
    if (isWorking || isComm) {{
      node.style.borderColor = meta.color;
      node.style.boxShadow = `0 0 24px ${{meta.color}}44, inset 0 0 12px ${{meta.color}}22`;
    }}

    const badgeClass = st.state === "working" ? "working" : (st.state === "done" ? "done" : (st.state === "error" ? "error" : ""));
    const toolHtml = st.tool ? `<div class="agent-tool-pill" title="${{st.tool}}">🔧 ${{st.tool}}</div>` : "";
    node.innerHTML = `
      <div class="agent-header">
        <span class="agent-icon">${{meta.icon}}</span>
        <span class="agent-name" style="color:${{meta.color}}">${{meta.name}}</span>
      </div>
      <div class="agent-role">${{meta.role}}</div>
      <span class="agent-badge ${{badgeClass}}" title="${{st.label || 'Chờ lệnh'}}">${{st.label || "Chờ lệnh"}}</span>
      ${{toolHtml}}
    `;
    nodesLayer.appendChild(node);
  }});

  // Render animated communication packet along curved Bezier path
  if (latest && DATA.meta[latest.from_agent] && DATA.meta[latest.to_agent]) {{
    const p1 = getPos(latest.from_agent);
    const p2 = getPos(latest.to_agent);
    const x1 = p1.x * 10, y1 = p1.y * 4.1;
    const x2 = p2.x * 10, y2 = p2.y * 4.1;
    const mx = (x1 + x2) / 2;
    const my = (y1 + y2) / 2 - 42;
    const pathD = `M ${{x1}} ${{y1}} Q ${{mx}} ${{my}} ${{x2}} ${{y2}}`;

    const color = DATA.meta[latest.from_agent].color || "#38bdf8";
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("id", "commPath");
    path.setAttribute("d", pathD);
    path.setAttribute("fill", "none");
    path.setAttribute("stroke", color);
    path.setAttribute("stroke-width", "3");
    path.setAttribute("stroke-linecap", "round");
    path.setAttribute("filter", "url(#glow)");
    path.setAttribute("marker-end", "url(#arrow)");
    activeRoute.appendChild(path);

    // Moving glowing packet
    const circle = document.createElementNS("http://www.w3.org/2000/svg", "circle");
    circle.setAttribute("r", "7");
    circle.setAttribute("fill", "#ffffff");
    circle.setAttribute("stroke", color);
    circle.setAttribute("stroke-width", "3");
    circle.setAttribute("filter", "url(#glow)");

    const anim = document.createElementNS("http://www.w3.org/2000/svg", "animateMotion");
    anim.setAttribute("dur", "1.4s");
    anim.setAttribute("repeatCount", "indefinite");
    anim.setAttribute("path", pathD);
    circle.appendChild(anim);
    packetLayer.appendChild(circle);

    const fromName = DATA.meta[latest.from_agent].name;
    const toName = DATA.meta[latest.to_agent].name;
    commBanner.innerHTML = `📡 <strong>${{fromName}}</strong> ➜ <strong>${{toName}}</strong>: ${{latest.message}}`;
  }}
</script>
</body>
</html>
"""
