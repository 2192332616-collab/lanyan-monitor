/* ============================================================
   陆上模拟练习 · 实时视频技术分析（单人：蓝天）
   ------------------------------------------------------------
   一个 Canvas 里完成三件事：
     1. 实时视频层     —— 默认渲染「陆上模拟练习」摄像头画面，可切换真实摄像头
     2. 3D 波形带      —— 3 通道信号在「通道轴 × 幅值 × 时间纵深」空间中的曲线
     3. 3D 蛙泳起伏    —— 身体在「高度 × 前后 × 时间」空间中的轨迹，末端挂姿态骨架
   三者共用一套透视投影，构成同一个 3D 整合空间。
   ============================================================ */
(function () {
  'use strict';

  var $ = function (id) { return document.getElementById(id); };

  // 数据变体：live.html 取初测基线，retest.html（或 ?m=retest）取复测模型
  var VARIANT = (function () {
    var m = (location.search.match(/[?&]m=(base|retest)/) || [])[1];
    if (m) { return m; }
    return /retest/i.test(location.pathname) ? 'retest' : 'base';
  })();
  var apiUrl = function (p) { return p + (p.indexOf('?') >= 0 ? '&' : '?') + 'm=' + VARIANT; };

  var S = {
    frame: null,
    prevBody: null,
    curBody: null,
    recvAt: 0,
    phase: 0,
    show: { bone: true, rise: true },
    es: null,
    camOn: false,
    srcMode: 'sim',   // sim | live | file
    fileUrl: null,
    fileName: '',
    paused: false
  };
  window.__ly = S;   // 便于排查/自动化检查当前运行态

  // 视频叠加骨架的对齐参数：拖动移动、滚轮缩放，存本地，刷新后保持
  S.align = (function () {
    try {
      var v = JSON.parse(localStorage.getItem('ly_align') || 'null');
      if (v && typeof v.dx === 'number' && typeof v.dy === 'number' && typeof v.sc === 'number') return v;
    } catch (e) {}
    return { dx: 0, dy: 0, sc: 1 };
  })();

  function saveAlign() {
    try { localStorage.setItem('ly_align', JSON.stringify(S.align)); } catch (e) {}
  }

  var COL = {
    accent: '#38bdf8',
    accent2: '#22d3ee',
    ok: '#34d399',
    warn: '#fbbf24',
    danger: '#f87171',
    orange: '#fb923c',
    pink: '#f472b6',
    muted: '#61758d',
    text2: '#93a9c2'
  };

  // 通道配色（与后端 waves3d.channels 顺序一致）
  var WAVE_COLORS = [COL.accent, COL.ok, COL.orange];

  /* ===================== 相机与投影 ===================== */

  var CAM = { x: 0, y: 1.28, z: 3.55, yaw: 0.0, tilt: 0.272, f: 780 };
  var CAM0 = { yaw: 0.0, tilt: 0.272, f: 780 };

  function project(x, y, z, W, H) {
    // 焦距随画布尺寸等比缩放：任何尺寸下 3D 图层都保持同样的画面占比
    var k = Math.min(W / REF.w, H / REF.h);
    var dx = x - CAM.x, dy = y - CAM.y, dz = z - CAM.z;
    var cyw = Math.cos(CAM.yaw), syw = Math.sin(CAM.yaw);
    var rx = dx * cyw - dz * syw;
    var rz0 = dx * syw + dz * cyw;
    var ct = Math.cos(CAM.tilt), st = Math.sin(CAM.tilt);
    var ry = dy * ct - rz0 * st;
    var rz = dy * st + rz0 * ct;
    if (rz > -0.28) return null;
    var f = (CAM.f * k) / -rz;
    return { x: W * 0.5 + rx * f, y: H * 0.54 - ry * f, s: f, d: -rz };
  }

  /* ===================== 画布 ===================== */

  var stage = $('stage');
  var cvBone = $('cv-bone');
  var cvRise = $('cv-rise');

  // 每个 3D 画布各自的取景基准（决定透视缩放的归一化尺度）
  var REF = { w: 900, h: 520 };

  function fitCanvas(el) {
    var dpr = window.devicePixelRatio || 1;
    var r = el.getBoundingClientRect();
    var w = Math.max(1, Math.round(r.width)), h = Math.max(1, Math.round(r.height));
    if (el.width !== Math.round(w * dpr) || el.height !== Math.round(h * dpr)) {
      el.width = Math.round(w * dpr);
      el.height = Math.round(h * dpr);
    }
    var ctx = el.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    return { ctx: ctx, w: w, h: h };
  }

  function alpha(hex, a) {
    var n = parseInt(hex.slice(1), 16);
    return 'rgba(' + ((n >> 16) & 255) + ',' + ((n >> 8) & 255) + ',' + (n & 255) + ',' + a + ')';
  }

  /* ===================== 模拟摄像头画面 ===================== */

  var simCanvas = document.createElement('canvas');
  simCanvas.width = 640;
  simCanvas.height = 360;
  var simCtx = simCanvas.getContext('2d');
  var lastSimAt = 0;

  function drawSimFrame(now) {
    if (now - lastSimAt < 33) return;
    lastSimAt = now;

    var W = simCanvas.width, H = simCanvas.height;
    var ctx = simCtx;

    // ---------- 陆上训练房：后墙 ----------
    var g = ctx.createLinearGradient(0, 0, 0, H * 0.44);
    g.addColorStop(0, '#26384a');
    g.addColorStop(1, '#1a2836');
    ctx.fillStyle = g;
    ctx.fillRect(0, 0, W, H * 0.44);

    // 墙面竖向木条
    ctx.strokeStyle = 'rgba(130,180,215,.13)';
    ctx.lineWidth = 1;
    for (var wx = 0; wx < W; wx += W / 16) {
      ctx.beginPath();
      ctx.moveTo(wx, 0);
      ctx.lineTo(wx, H * 0.44);
      ctx.stroke();
    }

    // ---------- 地面 ----------
    var horizon = H * 0.42;
    var fg = ctx.createLinearGradient(0, horizon, 0, H);
    fg.addColorStop(0, '#17262f');
    fg.addColorStop(1, '#0d1720');
    ctx.fillStyle = fg;
    ctx.fillRect(0, horizon, W, H - horizon);

    // 地面纵缝（向消失点收敛）
    ctx.strokeStyle = 'rgba(120,170,205,.11)';
    for (var i = 0; i < 9; i++) {
      var xt = W * (i / 8);
      ctx.beginPath();
      ctx.moveTo(W * 0.5 + (xt - W * 0.5) * 0.45, horizon);
      ctx.lineTo(W * 0.5 + (xt - W * 0.5) * 1.95, H);
      ctx.stroke();
    }
    // 地面横缝
    for (var j = 1; j <= 7; j++) {
      var yy = horizon + (H - horizon) * Math.pow(j / 7, 1.75);
      ctx.beginPath();
      ctx.moveTo(0, yy);
      ctx.lineTo(W, yy);
      ctx.stroke();
    }

    // ---------- 平板训练凳 ----------
    var bx0 = W * 0.085, bx1 = W * 0.905;
    var byMid = H * 0.665, bh = H * 0.055;

    // 落地阴影
    ctx.beginPath();
    ctx.ellipse(W * 0.5, byMid + bh * 2.6, W * 0.395, H * 0.022, 0, 0, Math.PI * 2);
    ctx.fillStyle = 'rgba(0,0,0,.42)';
    ctx.fill();

    // 凳腿：远端先画（会被凳面遮住），近端落地
    ctx.strokeStyle = '#44607a';
    ctx.lineWidth = Math.max(4, W * 0.0085);
    ctx.lineCap = 'round';
    [[bx0 + W * 0.05, -1], [bx1 - W * 0.05, -1],
     [bx0 + W * 0.05, 1], [bx1 - W * 0.05, 1]].forEach(function (L) {
      var y0 = byMid + L[1] * bh * 0.55;
      var y1 = byMid + bh * (L[1] > 0 ? 2.55 : 1.0);
      ctx.beginPath();
      ctx.moveTo(L[0], y0);
      ctx.lineTo(L[0] + L[1] * W * 0.008, y1);
      ctx.stroke();
    });

    // 凳面（近边更宽，形成斜俯视透视）
    ctx.beginPath();
    ctx.moveTo(bx0 + W * 0.024, byMid - bh);
    ctx.lineTo(bx1 - W * 0.024, byMid - bh);
    ctx.lineTo(bx1, byMid + bh);
    ctx.lineTo(bx0, byMid + bh);
    ctx.closePath();
    var bg = ctx.createLinearGradient(0, byMid - bh, 0, byMid + bh);
    bg.addColorStop(0, 'rgba(62,90,112,.96)');
    bg.addColorStop(0.42, 'rgba(46,70,88,.97)');
    bg.addColorStop(1, 'rgba(30,46,60,.98)');
    ctx.fillStyle = bg;
    ctx.fill();
    ctx.strokeStyle = 'rgba(56,189,248,.30)';
    ctx.lineWidth = 1.6;
    ctx.stroke();

    // 凳板厚度（前侧剖面）
    ctx.beginPath();
    ctx.moveTo(bx0, byMid + bh);
    ctx.lineTo(bx1, byMid + bh);
    ctx.strokeStyle = 'rgba(18,30,42,.96)';
    ctx.lineWidth = Math.max(4, H * 0.015);
    ctx.stroke();

    // 凳面皮质分隔缝
    ctx.strokeStyle = 'rgba(130,180,215,.16)';
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(bx0 + W * 0.012, byMid);
    ctx.lineTo(bx1 - W * 0.012, byMid);
    ctx.stroke();

    // ---------- 卧姿人体（与 3D 层同源骨架，保证画面与数据一致） ----------
    var body = S.curBody || [];
    if (body.length) {
      var pts = {};
      var cx = W * 0.47, cy = byMid + bh * 0.18;
      var scX = W * 0.66, scY = H * 0.54;
      var fy = 0;
      var trail = S.frame && S.frame.trail;
      if (trail && trail.length) fy = (trail[trail.length - 1][0] - 0.5) * H * 0.05;

      body.forEach(function (b) {
        pts[b.n] = {
          x: cx + b.x * scX,
          y: cy + (b.y - 0.52) * scY - fy,
        };
      });

      var seg = function (a, b, w, col) {
        if (!pts[a] || !pts[b]) return;
        ctx.beginPath();
        ctx.moveTo(pts[a].x, pts[a].y);
        ctx.lineTo(pts[b].x, pts[b].y);
        ctx.strokeStyle = col;
        ctx.lineWidth = w;
        ctx.lineCap = 'round';
        ctx.stroke();
      };

      // 身体压在凳面上的贴身阴影
      ctx.save();
      ctx.beginPath();
      ctx.ellipse(cx, cy + bh * 0.55, scX * 0.40, bh * 0.62, 0, 0, Math.PI * 2);
      ctx.fillStyle = 'rgba(0,0,0,.30)';
      ctx.fill();
      ctx.restore();

      // 压暗成实拍质感，把亮度让给上层 3D 数据
      seg('hip', 'kne', W * 0.020, 'rgba(120,162,194,.60)');
      seg('kne', 'ank', W * 0.016, 'rgba(114,156,188,.55)');
      seg('sho', 'hip', W * 0.023, 'rgba(132,176,208,.62)');
      seg('sho', 'elb', W * 0.015, 'rgba(114,156,188,.55)');
      seg('elb', 'wri', W * 0.012, 'rgba(110,150,182,.50)');

      if (pts.head) {
        ctx.beginPath();
        ctx.arc(pts.head.x, pts.head.y, W * 0.024, 0, Math.PI * 2);
        ctx.fillStyle = 'rgba(146,186,216,.58)';
        ctx.fill();
        ctx.strokeStyle = 'rgba(56,189,248,.24)';
        ctx.lineWidth = 1.4;
        ctx.stroke();
      }

      ['sho', 'hip', 'kne', 'elb', 'ank', 'wri'].forEach(function (k) {
        if (!pts[k]) return;
        ctx.beginPath();
        ctx.arc(pts[k].x, pts[k].y, Math.max(2.5, W * 0.006), 0, Math.PI * 2);
        ctx.fillStyle = 'rgba(226,244,255,.96)';
        ctx.fill();
      });
    }

    // ---------- 无人机 3D 重建：点云 + 扫描线 ----------
    for (var k2 = 0; k2 < 90; k2++) {
      var px = W * (((k2 * 137.5) % 1000) / 1000);
      var py = H * (0.26 + ((k2 * 61.7) % 1000) / 1000 * 0.66);
      var a2 = 0.07 + 0.11 * Math.abs(Math.sin(k2 * 1.7 + now * 0.0008));
      ctx.fillStyle = 'rgba(125,211,252,' + a2.toFixed(3) + ')';
      ctx.fillRect(px, py, 1.7, 1.7);
    }

    var scanY = H * 0.26 + ((now * 0.09) % (H * 0.66));
    var sg = ctx.createLinearGradient(0, scanY - H * 0.07, 0, scanY + 2);
    sg.addColorStop(0, 'rgba(34,211,238,0)');
    sg.addColorStop(1, 'rgba(34,211,238,.15)');
    ctx.fillStyle = sg;
    ctx.fillRect(0, scanY - H * 0.07, W, H * 0.07 + 2);
    ctx.fillStyle = 'rgba(34,211,238,.30)';
    ctx.fillRect(0, scanY, W, 1);

    // ---------- HUD：取景框 + 锁定框 + 十字 ----------
    var pad = Math.min(W, H) * 0.035;
    var cl = Math.min(W, H) * 0.078;
    ctx.strokeStyle = 'rgba(56,189,248,.50)';
    ctx.lineWidth = 1.6;
    [[pad, pad, 1, 1], [W - pad, pad, -1, 1],
     [pad, H - pad, 1, -1], [W - pad, H - pad, -1, -1]].forEach(function (c) {
      ctx.beginPath();
      ctx.moveTo(c[0], c[1] + c[3] * cl);
      ctx.lineTo(c[0], c[1]);
      ctx.lineTo(c[0] + c[2] * cl, c[1]);
      ctx.stroke();
    });

    var lw = W * 0.34, lh = H * 0.22;
    var lx = W * 0.47 + W * 0.03, ly = byMid - bh * 0.1;
    ctx.strokeStyle = 'rgba(34,211,238,.34)';
    ctx.lineWidth = 1;
    ctx.setLineDash([7, 6]);
    ctx.strokeRect(lx - lw / 2, ly - lh / 2, lw, lh);
    ctx.setLineDash([]);

    ctx.strokeStyle = 'rgba(34,211,238,.75)';
    ctx.beginPath();
    ctx.moveTo(lx - 9, ly); ctx.lineTo(lx + 9, ly);
    ctx.moveTo(lx, ly - 9); ctx.lineTo(lx, ly + 9);
    ctx.stroke();

    // ---------- 画面噪点 ----------
    ctx.fillStyle = 'rgba(255,255,255,.020)';
    for (var n = 0; n < 130; n++) {
      ctx.fillRect(Math.random() * W, Math.random() * H, 1.4, 1.4);
    }

    // ---------- 暗角 ----------
    var vg = ctx.createRadialGradient(W / 2, H / 2, H * 0.30, W / 2, H / 2, H * 0.92);
    vg.addColorStop(0, 'rgba(0,0,0,0)');
    vg.addColorStop(1, 'rgba(0,0,0,.44)');
    ctx.fillStyle = vg;
    ctx.fillRect(0, 0, W, H);

    // ---------- 图传水印 ----------
    ctx.font = Math.max(10, W * 0.015) + 'px "Bahnschrift",Consolas,monospace';
    ctx.fillStyle = 'rgba(160,200,225,.42)';
    ctx.textAlign = 'left';
    ctx.textBaseline = 'bottom';
    var d = new Date();
    var p2 = function (v) { return v < 10 ? '0' + v : '' + v; };
    ctx.fillText('UAV-01  3D-SCAN  ' + p2(d.getHours()) + ':' + p2(d.getMinutes()) + ':' + p2(d.getSeconds()), pad + 4, H - pad * 0.5);
  }

  /* ===================== 视频层 ===================== */

  /* ===================== 视频画面上的骨架与角度标注 ===================== */

  /* ---- 检测模式：把 MediaPipe 的 33 点直接贴在画面里的人身上（参考图效果） ---- */

  var LM = {
    nose: 0,
    lsho: 11, rsho: 12, lelb: 13, relb: 14, lwri: 15, rwri: 16,
    lhip: 23, rhip: 24, lkne: 25, rkne: 26, lank: 27, rank: 28
  };

  var LM_SEG = [
    [11, 12],
    [11, 13], [13, 15], [12, 14], [14, 16],
    [11, 23], [12, 24], [23, 24],
    [23, 25], [25, 27], [24, 26], [26, 28]
  ];

  function angleAt(a, b, c) {
    if (!a || !b || !c) return null;
    var v1x = a.x - b.x, v1y = a.y - b.y;
    var v2x = c.x - b.x, v2y = c.y - b.y;
    var n1 = Math.hypot(v1x, v1y), n2 = Math.hypot(v2x, v2y);
    if (n1 < 1 || n2 < 1) return null;
    var d = (v1x * v2x + v1y * v2y) / (n1 * n2);
    return Math.acos(Math.max(-1, Math.min(1, d))) * 180 / Math.PI;
  }

  function drawDetectedPose(ctx, W, H, lms) {
    var m = S.vmap;
    if (!m) return;

    // 画面坐标也做几何平滑：检测逐帧有 1–3px 抖动，不平滑时线条会「毛刺」
    S.poseSm = S.poseSm || {};
    function pt(i) {
      var l = lms[i];
      if (!l) return null;
      var vis = (l.visibility == null) ? 1 : l.visibility;
      if (vis < 0.30) { delete S.poseSm[i]; return null; }
      var x = m.ox + l.x * m.dw, y = m.oy + l.y * m.dh;
      var q = S.poseSm[i];
      if (q) {
        x = q.x + (x - q.x) * 0.45;
        y = q.y + (y - q.y) * 0.45;
      }
      S.poseSm[i] = { x: x, y: y };
      return { x: x, y: y };
    }

    var P = {};
    Object.keys(LM).forEach(function (k) { P[k] = pt(LM[k]); });

    var k = Math.min(W, H) / 420;
    var lw = Math.max(2.4, 3.6 * k);

    ctx.save();
    ctx.lineCap = 'round';
    ctx.lineJoin = 'round';

    function strokeSegs() {
      LM_SEG.forEach(function (s) {
        var a = pt(s[0]);
        var b = pt(s[1]);
        if (!a || !b) return;
        ctx.beginPath();
        ctx.moveTo(a.x, a.y);
        ctx.lineTo(b.x, b.y);
        ctx.stroke();
      });
    }

    // 骨骼线：先压一层暗描边（浅色墙面、白地垫上也能看清），再画纯白主线
    ctx.shadowBlur = 0;
    ctx.strokeStyle = 'rgba(4,12,18,.60)';
    ctx.lineWidth = lw + 2.8;
    strokeSegs();

    ctx.shadowColor = 'rgba(0,0,0,.45)';
    ctx.shadowBlur = 4;
    ctx.strokeStyle = 'rgba(255,255,255,.98)';
    ctx.lineWidth = lw;
    strokeSegs();
    ctx.shadowBlur = 0;

    // 关节：暗边半透明光圈 + 白色实心点（任何背景都压得住）
    [11, 12, 13, 14, 15, 16, 23, 24, 25, 26, 27, 28].forEach(function (i) {
      var p = pt(i);
      if (!p) return;
      ctx.beginPath();
      ctx.arc(p.x, p.y, 7.2 * k + 1.6, 0, Math.PI * 2);
      ctx.fillStyle = 'rgba(4,12,18,.42)';
      ctx.fill();
      ctx.beginPath();
      ctx.arc(p.x, p.y, 7.2 * k, 0, Math.PI * 2);
      ctx.fillStyle = 'rgba(255,255,255,.24)';
      ctx.fill();
      ctx.beginPath();
      ctx.arc(p.x, p.y, 3.4 * k, 0, Math.PI * 2);
      ctx.fillStyle = 'rgba(255,255,255,.98)';
      ctx.fill();
    });

    // 角度标注：肘 / 髋 / 膝（左右取可见的一侧）
    var fs = Math.max(12, Math.round(W * 0.0155));
    ctx.font = '600 ' + fs + 'px "Bahnschrift",Consolas,monospace';
    ctx.textBaseline = 'middle';

    function tag(val, p, dx, dy) {
      if (val == null || !p) return;
      var txt = val.toFixed(1) + '°';
      ctx.lineWidth = 3.4;
      ctx.strokeStyle = 'rgba(4,12,18,.8)';
      ctx.strokeText(txt, p.x + dx, p.y + dy);
      ctx.fillStyle = 'rgba(255,255,255,.98)';
      ctx.fillText(txt, p.x + dx, p.y + dy);
    }

    var du = Math.max(10, W * 0.012);
    var eL = angleAt(P.lsho, P.lelb, P.lwri);
    var eR = angleAt(P.rsho, P.relb, P.rwri);
    var hL = angleAt(P.lsho, P.lhip, P.lkne);
    var hR = angleAt(P.rsho, P.rhip, P.rkne);
    var kL = angleAt(P.lhip, P.lkne, P.lank);
    var kR = angleAt(P.rhip, P.rkne, P.rank);

    tag(eL, P.lelb, du * 0.6, -du * 0.9);
    tag(eR, P.relb, du * 0.6, -du * 0.9);
    tag(hL || hR, P.lhip || P.rhip, -du * 2.2, -du * 0.6);
    tag(kL || kR, P.lkne || P.rkne, du * 0.6, -du * 0.6);

    ctx.restore();
  }

  function drawPoseOverlay(ctx, W, H) {
    var lms = window.LYPose && window.LYPose.state.landmarks;
    if (lms && S.camOn && S.srcMode !== 'sim' && S.vmap) {
      drawDetectedPose(ctx, W, H, lms);
      return;
    }
    var body = S.curBody || [];
    if (!body.length) return;
    var AL = S.align || { dx: 0, dy: 0, sc: 1 };

    var cx = W * 0.50 + AL.dx * W;
    var cy = H * 0.60 + AL.dy * H;
    var scX = W * 0.60 * AL.sc;
    var scY = H * 0.50 * AL.sc;
    var fy = 0;
    var trail = S.frame && S.frame.trail;
    if (trail && trail.length) fy = (trail[trail.length - 1][0] - 0.5) * H * 0.05;

    var P = {};
    body.forEach(function (b) {
      P[b.n] = { x: cx + b.x * scX, y: cy + (b.y - 0.52) * scY - fy };
    });

    ctx.save();
    ctx.lineCap = 'round';
    ctx.lineJoin = 'round';
    ctx.lineWidth = Math.max(1.6, W * 0.0030);
    ctx.shadowColor = 'rgba(56,189,248,.55)';
    ctx.shadowBlur = 6;

    // 分部位配色，与画面左上图例一一对应：躯干白 / 腿部绿 / 手臂青
    var SEG = [
      ['sho', 'hip', 'rgba(226,242,255,.96)'],
      ['hip', 'kne', 'rgba(226,242,255,.96)'],
      ['kne', 'ank', 'rgba(52,211,153,.95)'],
      ['sho', 'elb', 'rgba(125,211,252,.95)'],
      ['elb', 'wri', 'rgba(125,211,252,.95)'],
      ['head', 'sho', 'rgba(226,242,255,.82)']
    ];
    SEG.forEach(function (s) {
      if (!P[s[0]] || !P[s[1]]) return;
      ctx.strokeStyle = s[2];
      ctx.beginPath();
      ctx.moveTo(P[s[0]].x, P[s[0]].y);
      ctx.lineTo(P[s[1]].x, P[s[1]].y);
      ctx.stroke();
    });
    ctx.shadowBlur = 0;

    // 关节点：外圈浅蓝、内芯白，模拟打点
    ['sho', 'hip', 'kne', 'elb', 'ank', 'wri'].forEach(function (k) {
      if (!P[k]) return;
      ctx.beginPath();
      ctx.arc(P[k].x, P[k].y, Math.max(2.6, W * 0.0052), 0, Math.PI * 2);
      ctx.fillStyle = '#f2fbff';
      ctx.fill();
      ctx.lineWidth = 1.2;
      ctx.strokeStyle = 'rgba(56,189,248,.9)';
      ctx.stroke();
    });
    if (P.head) {
      ctx.beginPath();
      ctx.arc(P.head.x, P.head.y, Math.max(4.2, W * 0.009), 0, Math.PI * 2);
      ctx.fillStyle = '#f2fbff';
      ctx.fill();
      ctx.lineWidth = 1.4;
      ctx.strokeStyle = 'rgba(56,189,248,.9)';
      ctx.stroke();
    }

    // 角度标注
    var jm = {};
    ((S.frame && S.frame.joints) || []).forEach(function (j) { jm[j.name] = j.value; });
    var fs = Math.max(11, Math.round(W * 0.0134));

    function tag(val, p, dx, dy) {
      if (!p || val == null) return;
      var txt = Math.round(val) + '°';
      ctx.font = '700 ' + fs + 'px "Bahnschrift",Consolas,monospace';
      ctx.textBaseline = 'middle';
      ctx.lineWidth = 3.2;
      ctx.strokeStyle = 'rgba(6,14,22,.82)';
      ctx.strokeText(txt, p.x + dx, p.y + dy);
      ctx.fillStyle = '#eaf6ff';
      ctx.fillText(txt, p.x + dx, p.y + dy);
    }

    // 角度标注：只保留 4 个主关节（肩屈 / 肘 / 髋 / 膝），避免画面被数字塞满
    var u = Math.max(10, W * 0.014);
    tag(jm['肩关节屈曲'], P.sho, -u * 2.4, -u * 1.5);
    tag(jm['肘关节角'], P.elb, u * 0.6, -u * 1.9);
    tag(jm['髋关节角'], P.hip, -u * 1.1, -u * 1.5);
    tag(jm['膝关节角'], P.kne, u * 0.3, -u * 1.7);
    ctx.restore();
  }

  var camEl = $('cam');

  function drawVideoLayer(ctx, W, H, now) {
    var src = null;
    if (S.camOn && camEl.readyState >= 2) {
      src = camEl;
    } else {
      drawSimFrame(now);
      src = simCanvas;
    }
    var vw = src.videoWidth || src.width;
    var vh = src.videoHeight || src.height;
    if (!vw || !vh) return;
    var scale = Math.max(W / vw, H / vh);
    var dw = vw * scale, dh = vh * scale;
    var ox = (W - dw) / 2, oy = (H - dh) / 2;
    ctx.drawImage(src, ox, oy, dw, dh);

    // 记录当前帧来源与 cover 变换，供姿态检测把关键点映射回画面坐标
    S.vsrc = src;
    S.vmap = { ox: ox, oy: oy, dw: dw, dh: dh };

    // 压暗 + 底部渐变，为 3D 图层让出对比
    ctx.fillStyle = 'rgba(4,10,16,.08)';
    ctx.fillRect(0, 0, W, H);
    var g = ctx.createLinearGradient(0, H * 0.60, 0, H);
    g.addColorStop(0, 'rgba(3,9,15,0)');
    g.addColorStop(1, 'rgba(3,9,15,.55)');
    ctx.fillStyle = g;
    ctx.fillRect(0, H * 0.60, W, H * 0.40);
  }

  /* ===================== 3D 空间网格 ===================== */

  function drawGrid(ctx, W, H, opt) {
    // 极简地面参考：横向 4 条 + 纵向 4 条。外圈包围盒、地平线一律不画。
    // opt 可指定所在平面高度、铺开范围，让两块画布各自的网格大小不同。
    var o = opt || {};
    var gY = (o.y == null) ? 0 : o.y;
    var xs = o.xs || [-1.5, -0.5, 0.5, 1.5];      // 纵向（沿 z 走向）
    var zs = o.zs || [-3.0, -2.0, -1.0, 0.0];     // 横向（沿 x 走向）
    var xHalf = (o.xHalf == null) ? 2.1 : o.xHalf;
    var zNear = (o.zNear == null) ? 0.15 : o.zNear;
    var zFar = (o.zFar == null) ? -3.1 : o.zFar;
    var a0 = (o.alpha == null) ? 0.30 : o.alpha;
    ctx.lineWidth = 1;

    for (var i = 0; i < zs.length; i++) {
      var a = project(-xHalf, gY, zs[i], W, H);
      var b = project(xHalf, gY, zs[i], W, H);
      if (!a || !b) continue;
      ctx.strokeStyle = 'rgba(56,189,248,' + (a0 - i * 0.045).toFixed(2) + ')';
      ctx.beginPath();
      ctx.moveTo(a.x, a.y);
      ctx.lineTo(b.x, b.y);
      ctx.stroke();
    }

    for (var j = 0; j < xs.length; j++) {
      var c1 = project(xs[j], gY, zFar, W, H);
      var c2 = project(xs[j], gY, zNear, W, H);
      if (!c1 || !c2) continue;
      ctx.strokeStyle = 'rgba(56,189,248,' + (a0 * 0.87 - j * 0.045).toFixed(2) + ')';
      ctx.beginPath();
      ctx.moveTo(c1.x, c1.y);
      ctx.lineTo(c2.x, c2.y);
      ctx.stroke();
    }
  }

  /* ===================== 3D 波形带 ===================== */

  function drawWaves(ctx, W, H) {
    var f = S.frame;
    if (!f || !f.waves3d) return;
    var data = f.waves3d.data || [];
    var names = f.waves3d.channels || [];
    var n = Math.max(1, f.waves3d.points || 1);

    var X0 = -1.72, X1 = 0.04;    // 横向 = 时间（左半区展开，避免纵深压缩糊成一片）
    var ZF = -1.05;               // 波形层所在的纵深面
    var YBASE = 0.18;             // 最低通道基准
    var YSTEP = 0.30;             // 通道纵向分层（瀑布式）
    var YAMP = 0.032;             // 单通道幅值（平缓、互不重叠）
    var KEEP = 36;                // 只画最近 36 点，避免高频采样糊成色块

    // 纵深参考面（三条通道共用）
    var f0 = project(X0, YBASE - YAMP * 1.2, ZF, W, H);
    var f1 = project(X1, YBASE - YAMP * 1.2, ZF, W, H);
    if (f0 && f1) {
      ctx.strokeStyle = 'rgba(56,189,248,.14)';
      ctx.lineWidth = 1;
      ctx.setLineDash([4, 6]);
      ctx.beginPath();
      ctx.moveTo(f0.x, f0.y);
      ctx.lineTo(f1.x, f1.y);
      ctx.stroke();
      ctx.setLineDash([]);
    }

    for (var ci = 0; ci < data.length; ci++) {
      var raw = data[ci];
      if (!raw || raw.length < 2) continue;
      var color = WAVE_COLORS[ci] || COL.accent;
      var by = YBASE + ci * YSTEP;
      var m = raw.length;
      var start0 = Math.max(0, m - KEEP);
      var seg = raw.slice(start0);
      var m2 = seg.length;

      // 5 点平滑，压制高频采样造成的锯齿
      var arr = [];
      for (var s = 0; s < m2; s++) {
        var sum = 0, cnt = 0;
        for (var q = -2; q <= 2; q++) {
          var idx = s + q;
          if (idx < 0 || idx >= m2) continue;
          sum += seg[idx]; cnt += 1;
        }
        arr.push(sum / Math.max(1, cnt));
      }
      m = m2;

      var px = function (i) { return X0 + (i / (m - 1)) * (X1 - X0); };

      // 主曲线（纯净描边，不加光晕，避免密集采样叠成色块）
      ctx.beginPath();
      var started = false;
      for (var j = 0; j < m; j++) {
        var p = project(px(j), by + arr[j] * YAMP, ZF, W, H);
        if (!p) { started = false; continue; }
        if (!started) { ctx.moveTo(p.x, p.y); started = true; }
        else ctx.lineTo(p.x, p.y);
      }
      // 外层柔光（同色低透明，只做轮廓：不加 shadowBlur，避免密集采样糊成块）
      ctx.lineJoin = 'round';
      ctx.lineCap = 'round';
      ctx.strokeStyle = alpha(color, 0.14);
      ctx.lineWidth = 3.4;
      ctx.stroke();
      // 主曲线
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.4;
      ctx.stroke();

      // 通道标签（左侧）
      var lp = project(X0 - 0.04, by + YAMP * 0.4, ZF, W, H);
      if (lp) {
        ctx.font = '9.5px "PingFang SC","Microsoft YaHei",sans-serif';
        ctx.fillStyle = alpha(color, 0.92);
        ctx.textAlign = 'right';
        ctx.textBaseline = 'middle';
        ctx.fillText(names[ci] || '', lp.x, lp.y);
      }

      // 最新点光斑
      var ep = project(X1, by + arr[m - 1] * YAMP, ZF, W, H);
      if (ep) {
        ctx.beginPath();
        ctx.arc(ep.x, ep.y, 2.6, 0, Math.PI * 2);
        ctx.fillStyle = color;
        ctx.shadowColor = color;
        ctx.shadowBlur = 10;
        ctx.fill();
        ctx.shadowBlur = 0;
      }
    }

    // 波形区标题（固定在画布左上，不参与投影，避免与起伏标题重叠）
    ctx.font = '10px "PingFang SC","Microsoft YaHei",sans-serif';
    ctx.fillStyle = 'rgba(150,200,230,.70)';
    ctx.textAlign = 'left';
    ctx.textBaseline = 'top';
    ctx.fillText('3D 波形 · 通道 × 幅值 × 时间', 14, 34);
  }

  /* ===================== 3D 蛙泳起伏 ===================== */

  function drawRise(ctx, W, H) {
    var f = S.frame;
    // 有真实检测数据时，起伏曲线跟视频里的人同步；否则回落到演示数据
    var real = (S.realTrail && S.realTrail.length >= 6) ? S.realTrail : null;
    var src = real || (f && f.trail);
    if (!src || src.length < 2) return;

    // 时间窗固定为「最近 4 个起伏」：取 4 个周期后再均匀降采样到 17 个点
    var PERIOD_PTS = real ? 20 : 14;
    var KEEP = Math.min(src.length, PERIOD_PTS * 4);
    var raw40 = src.slice(-KEEP);
    var TARGET = 17;
    var tr = [];
    if (raw40.length <= TARGET) {
      tr = raw40.slice();
    } else {
      for (var i0 = 0; i0 < TARGET; i0++) {
        tr.push(raw40[Math.round(i0 * (raw40.length - 1) / (TARGET - 1))]);
      }
    }
    // 真实数据的量纲不是 0..1，按当前窗口做极值拉伸，保证 4 个波峰完整落在画面内
    var hmin = 1e9, hmax = -1e9, smin = 1e9, smax = -1e9;
    if (real) {
      tr.forEach(function (q) {
        if (q[0] < hmin) hmin = q[0];
        if (q[0] > hmax) hmax = q[0];
        if (q[1] < smin) smin = q[1];
        if (q[1] > smax) smax = q[1];
      });
    }
    var hspan = hmax - hmin, sspan = smax - smin;
    function hOf(v) { return real ? ((v - hmin) / (hspan || 1)) : v; }
    function sOf(v) { return real ? (((v - smin) / (sspan || 1)) - 0.5) * 1.6 : v; }
    var n = tr.length;

    // 真实检测有微小抖动，做 3 点加权平滑（1-2-1），曲线才不会抖成锯齿
    function smoothAt(idx, col) {
      var a = tr[Math.max(0, idx - 1)][col];
      var b = tr[idx][col];
      var c = tr[Math.min(n - 1, idx + 1)][col];
      return (a + b * 2 + c) / 4;
    }
    // 三维语义：x=时间，y=起伏高度，z=前后位移。
    // 独立画布内居中展开：时间轴横向铺满，前后位移做纵深。
    var RX0 = -0.94, RX1 = 0.94;
    var YBASE = 0.02, YAMP = 0.70;
    var ZC = -0.92, ZD = 1.05;

    // 不再画基准虚线：外圈直线会和小网格抢视线，只留轨迹本身

    // 起伏曲线（不再画填充带与幕帘竖线：密集叠加会糊成一片橙色块）
    var pts = [];
    for (var i = 0; i < n; i++) {
      var hh = hOf(real ? smoothAt(i, 0) : tr[i][0]);
      var ss = sOf(real ? smoothAt(i, 1) : tr[i][1]);
      var tt = i / (n - 1);
      var p = project(RX0 + tt * (RX1 - RX0), YBASE + hh * YAMP, ZC + ss * ZD, W, H);
      pts.push(p);
    }

    // 主曲线
    ctx.beginPath();
    var start = false;
    for (var b = 0; b < pts.length; b++) {
      var pb = pts[b];
      if (!pb) { start = false; continue; }
      if (!start) { ctx.moveTo(pb.x, pb.y); start = true; }
      else ctx.lineTo(pb.x, pb.y);
    }
    if (start) {
      ctx.strokeStyle = 'rgba(251,146,60,.55)';
      ctx.lineWidth = 2.2;
      ctx.lineJoin = 'round';
      ctx.stroke();
    }

    // 轨迹点：少而大，越新越亮，形成清晰的一串珠子
    for (var k = 0; k < pts.length; k++) {
      var pk = pts[k];
      if (!pk) continue;
      var tp = k / Math.max(1, pts.length - 1);
      ctx.beginPath();
      ctx.arc(pk.x, pk.y, 2.0 + tp * 1.8, 0, Math.PI * 2);
      ctx.fillStyle = 'rgba(253,186,116,' + (0.35 + tp * 0.6) + ')';
      ctx.fill();
    }

    // 末端高点：小而实，不加光晕（光晕会盖住相邻的点）
    var ep = pts[pts.length - 1];
    if (ep) {
      ctx.beginPath();
      ctx.arc(ep.x, ep.y, 3.2, 0, Math.PI * 2);
      ctx.fillStyle = 'rgba(253,186,116,1)';
      ctx.fill();
      ctx.beginPath();
      ctx.arc(ep.x, ep.y, 1.3, 0, Math.PI * 2);
      ctx.fillStyle = '#fff7ed';
      ctx.fill();
    }

    // 起伏幅度标注（右上角，不打标题——面板已自带标题）
    if (ep) {
      var hNow = hOf(tr[tr.length - 1][0]);
      ctx.font = '10px "Bahnschrift",Consolas,monospace';
      ctx.fillStyle = 'rgba(253,186,116,.92)';
      ctx.textAlign = 'right';
      ctx.textBaseline = 'bottom';
      ctx.fillText('当前起伏 ' + (hNow * 100).toFixed(0) + '%', W - 10, H - 8);
    }
  }

  /* ===================== 姿态骨架（3D） ===================== */

  // 真实检测点 → 3D 骨架点（让左侧 3D 图跟着视频里的人一起动）
  var REAL_MAP = [
    ['head', 0], ['neck', 11], ['neckR', 12],
    ['lsho', 11], ['rsho', 12], ['lelb', 13], ['relb', 14], ['lwri', 15], ['rwri', 16],
    ['lhip', 23], ['rhip', 24], ['lkne', 25], ['rkne', 26], ['lank', 27], ['rank', 28]
  ];

  function detectedBody() {
    var L = window.LYPose && window.LYPose.state.landmarks;
    if (!L || L.length < 29) return null;
    var hipMx = (L[23].x + L[24].x) / 2, hipMy = (L[23].y + L[24].y) / 2;
    var shoMx = (L[11].x + L[12].x) / 2, shoMy = (L[11].y + L[12].y) / 2;
    var tl = Math.hypot(shoMx - hipMx, shoMy - hipMy);
    if (!(tl > 0.03)) return null;
    tl = Math.min(0.34, Math.max(0.09, tl));
    var z0 = ((L[23].z || 0) + (L[24].z || 0)) / 2;
    var out = [];
    REAL_MAP.forEach(function (m) {
      var l = L[m[1]];
      if (!l) return;
      var v = l.visibility == null ? 1 : l.visibility;
      if (v < 0.25) return;
      out.push({
        n: m[0],
        x: (l.x - hipMx) / tl,
        y: (hipMy - l.y) / tl,
        z: Math.max(-1.4, Math.min(1.4, ((l.z || 0) - z0) * 1.5))
      });
    });
    return out.length >= 6 ? out : null;
  }

  // 检测点做指数平滑：抑制逐帧抖动，骨架与 3D 图才「规整」
  function smoothBody3d(next) {
    if (!next || !next.length) {
      S.body3dS = null;
      S.body3d = null;
      return;
    }
    var prev = S.body3dS || [];
    var map = {};
    prev.forEach(function (p) { map[p.n] = p; });
    var A = 0.34;
    S.body3dS = next.map(function (p) {
      var q = map[p.n];
      if (!q) return p;
      return {
        n: p.n,
        x: q.x + (p.x - q.x) * A,
        y: q.y + (p.y - q.y) * A,
        z: q.z + (p.z - q.z) * A
      };
    });
    S.body3d = S.body3dS;
  }

  // 真实点的双侧绘制：躯干白 / 手臂青 / 腿绿，与图例一致
  function drawRealBody(ctx, W, H) {
    var pts = S.body3d;
    if (!pts || !pts.length) return;
    var Bd = {};
    pts.forEach(function (p) { Bd[p.n] = p; });

    // 水平面铺开：横向照抄画面左右，画面上下映射成很浅的前后位移，
    // 这样人躺在水平面上做动作，骨架就是一块规整的水平投影，不会竖起来乱摆。
    // （纯 3D 透视会把水平面纵向压成一条线，这里改用等距映射 + 一点深度错位）
    var minX = 1e9, maxX = -1e9, minY = 1e9, maxY = -1e9;
    pts.forEach(function (p) {
      if (p.x < minX) minX = p.x;
      if (p.x > maxX) maxX = p.x;
      if (p.y < minY) minY = p.y;
      if (p.y > maxY) maxY = p.y;
    });
    var cX = (minX + maxX) / 2, cY = (minY + maxY) / 2;
    var spanX = Math.max(0.6, maxX - minX);
    var kx = (W * 0.74) / spanX;
    var ky = kx * 0.30;

    function P(n) {
      var b = Bd[n];
      if (!b) return null;
      return {
        x: W * 0.50 + (b.x - cX) * kx + b.z * W * 0.014,
        y: H * 0.56 - (b.y - cY) * ky + b.z * H * 0.012,
        s: 0
      };
    }

    ctx.save();
    ctx.lineCap = 'round';
    ctx.lineJoin = 'round';

    var k = Math.min(W, H) / 380;

    function seg(a, b, w, col) {
      var p1 = P(a), p2 = P(b);
      if (!p1 || !p2) return;
      ctx.beginPath();
      ctx.moveTo(p1.x, p1.y);
      ctx.lineTo(p2.x, p2.y);
      ctx.strokeStyle = col;
      ctx.lineWidth = w;
      ctx.stroke();
    }

    var wT = Math.max(2.0, 3.0 * k);
    var wL = Math.max(1.6, 2.4 * k);
    var WHITE = 'rgba(226,242,255,.97)';
    var CYAN = 'rgba(125,211,252,.95)';
    var GREEN = 'rgba(52,211,153,.95)';

    ctx.shadowColor = 'rgba(56,189,248,.65)';
    ctx.shadowBlur = 6;

    seg('neck', 'lsho', wT, WHITE);
    seg('neck', 'rsho', wT, WHITE);
    seg('neck', 'lhip', wT, WHITE);
    seg('neck', 'rhip', wT, WHITE);
    seg('lhip', 'rhip', wT, WHITE);
    seg('neck', 'head', wL, 'rgba(226,242,255,.82)');

    seg('lsho', 'lelb', wL, CYAN); seg('lelb', 'lwri', wL, CYAN);
    seg('rsho', 'relb', wL, CYAN); seg('relb', 'rwri', wL, CYAN);

    seg('lhip', 'lkne', wL, GREEN); seg('lkne', 'lank', wL, GREEN);
    seg('rhip', 'rkne', wL, GREEN); seg('rkne', 'rank', wL, GREEN);

    ctx.shadowBlur = 0;

    ['lsho', 'rsho', 'lelb', 'relb', 'lwri', 'rwri', 'lhip', 'rhip', 'lkne', 'rkne', 'lank', 'rank']
      .forEach(function (n) {
        var p = P(n);
        if (!p) return;
        ctx.beginPath();
        ctx.arc(p.x, p.y, Math.max(2.6, 3.6 * k), 0, Math.PI * 2);
        ctx.fillStyle = '#e0f2fe';
        ctx.shadowColor = '#38bdf8';
        ctx.shadowBlur = 8;
        ctx.fill();
        ctx.shadowBlur = 0;
      });

    var ph = P('head');
    if (ph) {
      ctx.beginPath();
      ctx.arc(ph.x, ph.y, Math.max(4.2, 6.2 * k), 0, Math.PI * 2);
      ctx.fillStyle = 'rgba(226,242,255,.97)';
      ctx.shadowColor = '#38bdf8';
      ctx.shadowBlur = 10;
      ctx.fill();
      ctx.shadowBlur = 0;
    }

    ctx.restore();
  }

  function drawBody(ctx, W, H) {
    if (S.body3d && S.body3d.length) { drawRealBody(ctx, W, H); return; }
    var body = S.curBody;
    if (!body || !body.length) return;
    var tr = S.frame && S.frame.trail;
    var hEnd = tr && tr.length ? tr[tr.length - 1][0] : 0.5;
    var sEnd = tr && tr.length ? tr[tr.length - 1][1] : 0;

    // 骨架摆位：俯卧姿在 y 方向只有 0.2 左右的高度差，必须放大纵向比例，
    // 否则骨架会缩成画布中间一条几像素的扁线。
    var BX = 0.38 + sEnd * 0.06;
    var BZ = 0.10;
    var BY = 0.20 + hEnd * 0.06;

    var Bd = {};
    body.forEach(function (b) { Bd[b.n] = b; });

    function projAt(n, zoff) {
      var b = Bd[n];
      if (!b) return null;
      return project(BX + b.x * 3.2, BY + (b.y - 0.5) * 6.0, BZ + (zoff || 0), W, H);
    }

    var P = {};
    body.forEach(function (b) {
      P[b.n] = projAt(b.n, 0);
    });

    function seg(a, b, w, col, M) {
      var m = M || P;
      if (!m[a] || !m[b]) return;
      ctx.beginPath();
      ctx.moveTo(m[a].x, m[a].y);
      ctx.lineTo(m[b].x, m[b].y);
      ctx.strokeStyle = col;
      ctx.lineWidth = w;
      ctx.lineCap = 'round';
      ctx.stroke();
    }

    var sc = P.sho ? P.sho.s / 262 : 1;
    var wBody = Math.max(2.2, 3.4 * sc);
    var wLimb = Math.max(1.8, 2.6 * sc);

    ctx.shadowColor = 'rgba(56,189,248,.85)';
    ctx.shadowBlur = 12;

    // 颜色分工：躯干白、腿部绿、手臂青（与上方图例一致，方便一眼分辨哪段在动）
    seg('sho', 'hip', wBody, 'rgba(226,242,255,.97)');
    seg('hip', 'kne', wBody, 'rgba(226,242,255,.97)');
    seg('kne', 'ank', wLimb, 'rgba(52,211,153,.95)');
    seg('sho', 'elb', wLimb, 'rgba(125,211,252,.95)');
    seg('elb', 'wri', wLimb, 'rgba(125,211,252,.95)');
    if (P.head && P.sho) {
      seg('head', 'sho', wLimb, 'rgba(226,242,255,.8)');
    }

    ctx.shadowBlur = 0;

    // 关节
    ['sho', 'hip', 'kne', 'elb', 'ank', 'wri'].forEach(function (k) {
      if (!P[k]) return;
      ctx.beginPath();
      ctx.arc(P[k].x, P[k].y, Math.max(3.2, 4.4 * sc), 0, Math.PI * 2);
      ctx.fillStyle = '#e0f2fe';
      ctx.shadowColor = '#38bdf8';
      ctx.shadowBlur = 10;
      ctx.fill();
      ctx.shadowBlur = 0;
    });

    // 头
    if (P.head) {
      ctx.beginPath();
      ctx.arc(P.head.x, P.head.y, Math.max(4.6, 7.4 * sc), 0, Math.PI * 2);
      ctx.fillStyle = 'rgba(226,242,255,.97)';
      ctx.shadowColor = '#38bdf8';
      ctx.shadowBlur = 14;
      ctx.fill();
      ctx.shadowBlur = 0;
    }
  }

  /* ===================== 主渲染循环 ===================== */

  function bodyAt(now) {
    // 8Hz 数据下做线性插值，让骨架动作连续
    var a = S.prevBody, b = S.curBody;
    if (!a || !b) return b;
    var t = Math.min(1, (now - S.recvAt) / 125);
    if (t >= 1) return b;
    var map = {};
    a.forEach(function (p) { map[p.n] = p; });
    return b.map(function (p) {
      var q = map[p.n];
      if (!q) return p;
      return { n: p.n, x: q.x + (p.x - q.x) * t, y: q.y + (p.y - q.y) * t };
    });
  }

  var lastPaint = 0;

  function loop(now) {
    // 限帧到 ~30fps：三个画布逐帧重绘很吃 GPU，降帧后拖动与截图都不再卡
    if (now - lastPaint < 32) {
      requestAnimationFrame(loop);
      return;
    }
    lastPaint = now;
    // 单帧异常不能中断动画循环（首帧往往还没有 SSE 数据）
    try {
      renderFrame(now);
    } catch (e) {
      if (window.console && console.warn) console.warn('[live] frame error', e);
    }
    requestAnimationFrame(loop);
  }

  function renderFrame(now) {
    var c = fitCanvas(stage);
    var ctx = c.ctx, W = c.w, H = c.h;
    // 每帧必须清屏：不清屏时上一帧的轨迹会一直叠加，几秒后糊成一片色块
    ctx.clearRect(0, 0, W, H);
    ctx.fillStyle = '#04101a';
    ctx.fillRect(0, 0, W, H);

    // 相位外推
    if (S.frame && !S.paused) {
      var dt = (now - S.recvAt) / 1000;
      var cs = S.frame.cycle.cycle_s || 1.7;
      S.phase = (S.frame.cycle.phase + dt / cs) % 1;
      S.curBody = bodyAt(now);
    }

    // 姿态检测：约 12fps，只在有真实画面时跑（用上一帧缓存的视频源，结果本帧即可绘制）
    if (S.camOn && S.srcMode !== 'sim' && S.vsrc && window.LYPose) {
      if (!S.poseAt || now - S.poseAt > 80) {
        S.poseAt = now;
        window.LYPose.detect(S.vsrc, now);
      }
      var ps = window.LYPose.state;
      var tagTxt = ps.landmarks ? ('实时贴合 · ' + (ps.delegate || 'CPU'))
        : (ps.err ? '姿态模型不可用 · 手动对齐' : '33 点 · 等待人体');
      if ($('recon-tag') && $('recon-tag').textContent !== tagTxt) $('recon-tag').textContent = tagTxt;
      S.body3d = detectedBody();
      smoothBody3d(S.body3d);
      // 用真实检测驱动 3D 起伏：肩髋中点高度 + 髋部前后位移
      if (S.body3d && S.body3d.length) {
        var bm = {};
        S.body3d.forEach(function (p) { bm[p.n] = p; });
        var shY = (bm.lsho && bm.rsho) ? (bm.lsho.y + bm.rsho.y) / 2 : (bm.neck ? bm.neck.y : 0);
        var hpY = (bm.lhip && bm.rhip) ? (bm.lhip.y + bm.rhip.y) / 2 : shY - 1;
        var hpZ = (bm.lhip && bm.rhip) ? (bm.lhip.z + bm.rhip.z) / 2 : 0;
        S.realTrail = S.realTrail || [];
        S.realTrail.push([shY * 0.55 + hpY * 0.45, hpZ]);
        if (S.realTrail.length > 180) S.realTrail.shift();
      }
    } else {
      smoothBody3d(null);
      S.realTrail = null;
    }

    drawVideoLayer(ctx, W, H, now);
    if (S.show.bone) drawPoseOverlay(ctx, W, H);

    var c3 = fitCanvas(cvBone);
    c3.ctx.clearRect(0, 0, c3.w, c3.h);
    if (S.show.bone) {
      // 取景基准贴近画布真实像素：过大的 REF 会把整个 3D 场景缩成画布中间一小块
      REF.w = 660; REF.h = 380;
      // 骨架图：横断面收小，只托住水平面上的骨架，不与骨架构图抢视线
      drawGrid(c3.ctx, c3.w, c3.h, {
        xs: [-0.58, -0.19, 0.19, 0.58],
        zs: [-2.10, -1.55, -1.00, -0.62],
        xHalf: 0.78, zNear: -0.50, zFar: -2.20, alpha: 0.20
      });
      if (S.curBody) drawBody(c3.ctx, c3.w, c3.h);
    }

    var c4 = fitCanvas(cvRise);
    c4.ctx.clearRect(0, 0, c4.w, c4.h);
    if (S.show.rise) {
      REF.w = 360; REF.h = 230;
      // 起伏图：网格横向铺满整块画布，纵深收一点，把视野让给曲线本身
      drawGrid(c4.ctx, c4.w, c4.h, {
        y: 0.20,
        xs: [-2.6, -1.3, 0, 1.3, 2.6],
        zs: [-2.95, -2.05, -1.15, -0.35],
        xHalf: 3.30, zNear: 0.30, zFar: -3.15, alpha: 0.24
      });
      drawRise(c4.ctx, c4.w, c4.h);
    }

    requestAnimationFrame(loop);
  }

  /* ===================== DOM 渲染 ===================== */

  function levelColor(sc) {
    return sc >= 82 ? COL.ok : (sc >= 58 ? COL.warn : COL.danger);
  }

  function renderReport(f) {
    var rp = f.report || {};
    $('rep-reps').textContent = rp.reps != null ? rp.reps + ' 次' : '--';
    $('rep-chain').textContent = rp.chain_score != null ? rp.chain_score : '--';
    $('rep-align').textContent = rp.align_dev != null ? rp.align_dev.toFixed(1) : '--';
    $('rep-line').textContent = (rp.date || '') + ' · 有效帧 ' + (rp.valid_frames || 0) +
      ' · 关键点 ' + (rp.points || 33) + ' 点';
    if ($('recon-tag') && S.srcMode === 'sim') {
      $('recon-tag').textContent = '已重建 ' + (rp.points || 33) + ' 点';
    }
  }

  function renderNorms(list) {
    var pass = 0, html = '';
    list.forEach(function (n) {
      if (n.pass) pass += 1;
      html +=
        '<div class="norm-row ' + (n.pass ? 'ok' : 'no') + '">' +
          '<span class="nr-name">' + n.name + '</span>' +
          '<span class="nr-std">标准 ' + n.standard + '</span>' +
          '<span class="nr-val">' + n.value + n.unit + '</span>' +
          '<span class="nr-flag">' + (n.pass ? '达标' : '未达标') + '</span>' +
        '</div>';
    });
    $('norm-list').innerHTML = html;
    var tag = $('norm-tag');
    tag.textContent = pass + ' / ' + list.length + ' 项达标';
    tag.className = 'card-tag' + (pass === list.length ? ' ok' : '');
  }

  function renderJoints(list) {
    var html = '';
    list.forEach(function (j) {
      html +=
        '<div class="joint-row">' +
          '<span class="jr-name">' + j.name + '<em>' + j.note + '</em></span>' +
          '<b class="jr-val">' + j.value + '°</b>' +
        '</div>';
    });
    $('joint-list').innerHTML = html;
  }

  function renderLineEval(le) {
    var list = le.items || [];
    var html = '';
    list.forEach(function (it) {
      var cls = it.status === '正常' ? 'ok' : (it.status === '轻微' ? 'warn' : 'bad');
      html +=
        '<div class="line-row ' + cls + '">' +
          '<div class="lr-main">' +
            '<div class="lr-name">' + it.name + '</div>' +
            '<div class="lr-desc">' + it.desc + '</div>' +
          '</div>' +
          '<div class="lr-val">' + it.value + '<span>' + it.unit + '</span></div>' +
          '<div class="lr-st">' + it.status + '</div>' +
        '</div>';
    });
    $('line-list').innerHTML = html || '<div class="empty">等待分析 ...</div>';
    var tag = $('line-score');
    tag.textContent = '失衡评分 ' + le.score + ' 分';
    tag.className = 'card-tag' + (le.score >= 82 ? ' ok' : '');
  }

  var MUSCLE_COLOR = {
    '主要发力': '#38bdf8',
    '主要参与': '#22d3ee',
    '协同参与': '#fbbf24',
    '稳定参与': '#64748b'
  };

  function renderMuscles(list) {
    var html = '';
    list.forEach(function (m) {
      var c = MUSCLE_COLOR[m.level] || '#38bdf8';
      html +=
        '<div class="muscle-row">' +
          '<span class="mr-name">' + m.name + '</span>' +
          '<span class="mr-bar"><i style="width:' + m.pct + '%;background:' + c + '"></i></span>' +
          '<span class="mr-pct">' + m.pct + '%</span>' +
          '<span class="mr-lv" style="color:' + c + '">' + m.level + '</span>' +
        '</div>';
    });
    $('muscle-list').innerHTML = html || '<div class="empty">等待分析 ...</div>';
  }

  function renderGrade(g) {
    var html = '';
    (g.rows || []).forEach(function (r) {
      var c = levelColor(r.score);
      html +=
        '<div class="grade-cell">' +
          '<div class="gc-top"><span class="gc-name">' + r.name + '</span>' +
            '<span class="gc-weight">权重 ' + r.weight + '%</span></div>' +
          '<div class="gc-score" style="color:' + c + '">' + r.score + '<span>分</span></div>' +
          '<div class="gc-bar"><i style="width:' + r.score + '%;background:' + c + '"></i></div>' +
          '<div class="gc-w">加权计入总评 ' + r.weighted + ' 分</div>' +
        '</div>';
    });
    html +=
      '<div class="grade-cell" style="grid-column:1 / -1">' +
        '<div class="gc-top"><span class="gc-name">综合评分</span>' +
          '<span class="gc-weight">四项加权合计</span></div>' +
        '<div class="gc-score" style="color:' + levelColor(g.total) + '">' + g.total + '<span>分</span></div>' +
      '</div>';
    $('grade-grid').innerHTML = html;
  }

  function renderAssessment(as) {
    var cm = as.compensation || {};
    var t = $('comp-title');
    t.textContent = cm.title || '--';
    t.className = 'comp-title' + (cm.level === 'warn' ? ' warn' : '');
    $('comp-desc').textContent = cm.desc || '';
    $('posture-text').textContent = as.posture || '等待分析 ...';
    var hl = '';
    (as.highlights || []).forEach(function (x) {
      hl += '<span class="hl-chip">' + x + '</span>';
    });
    $('hl-list').innerHTML = hl;
    var ad = as.advice || {};
    $('adv-title').textContent = ad.title || '--';
    $('adv-text').textContent = ad.text || '';
  }

  function renderStatus(f) {    var WINDOW_S = 5.0;
    var cur = f.cycle.phase * WINDOW_S;
    $('stat-t').innerHTML = cur.toFixed(1) + '<span>s</span>';
    if (S.srcMode === 'file' && camEl && isFinite(camEl.duration) && camEl.duration > 0) {
      // 导入本地视频时，播放器显示视频自身进度
      $('pl-cur').textContent = camEl.currentTime.toFixed(1);
      $('pl-total').textContent = camEl.duration.toFixed(1);
      $('pl-fill').style.width = ((camEl.currentTime / camEl.duration) * 100).toFixed(1) + '%';
    } else {
      $('pl-cur').textContent = cur.toFixed(1);
      $('pl-total').textContent = WINDOW_S.toFixed(1);
      $('pl-fill').style.width = (f.cycle.phase * 100).toFixed(1) + '%';
    }
    $('stat-act').textContent = '蛙泳 · 陆上模拟';
    if ($('uav-line') && f.uav) {
      $('uav-line').textContent = f.uav.id + ' · ' + f.uav.alt_m.toFixed(2) + 'm · ' +
        f.uav.precision_cm.toFixed(1) + 'cm';
    }
  }

  function renderMetrics(list) {
    var html = '';
    list.forEach(function (m) {
      var pct = Math.max(2, Math.min(100, m.score));
      html +=
        '<div class="metric-item ' + m.level + '">' +
          '<div class="mi-head">' +
            '<span class="mi-name">' + m.name + '</span>' +
            '<span class="mi-value">' + m.display + '</span>' +
            '<span class="mi-unit">' + m.unit + '</span>' +
          '</div>' +
          '<div class="mi-bar"><div class="mi-fill" style="width:' + pct + '%"></div></div>' +
          '<div class="mi-foot">' +
            '<span>参考 ' + m.target[0] + '–' + m.target[1] + ' ' + m.unit + '</span>' +
            '<span class="mi-score">' + m.score + ' 分</span>' +
          '</div>' +
        '</div>';
    });
    $('metric-list').innerHTML = html;
    $('metric-tag').textContent = list.length + ' 项';
  }

  function renderDiagnoses(list) {
    var order = { bad: 0, warn: 1, ok: 2 };
    var sorted = list.slice().sort(function (a, b) {
      return (order[a.status] - order[b.status]) || (a.score - b.score);
    });
    var html = '';
    sorted.forEach(function (d) {
      var flag = d.status === 'bad' ? '需干预' : (d.status === 'warn' ? '关注' : '达标');
      html +=
        '<div class="dx-card ' + d.status + '">' +
          '<div class="dx-top">' +
            '<span class="dx-name">' + d.name + '</span>' +
            '<span class="dx-flag">' + flag + '</span>' +
            '<span class="dx-score">' + d.score + '</span>' +
          '</div>' +
          '<div class="dx-evi">' + d.evidence + '</div>' +
          '<div class="dx-adv">' + d.advice + '</div>' +
        '</div>';
    });
    $('dx-list').innerHTML = html;

    var bad = list.filter(function (d) { return d.status === 'bad'; }).length;
    var warn = list.filter(function (d) { return d.status === 'warn'; }).length;
    var tag = $('dx-tag');
    tag.textContent = bad > 0 ? (bad + ' 项需干预') : (warn > 0 ? (warn + ' 项关注') : '全部达标');
    tag.className = 'panel-tag' + (bad > 0 ? ' danger has' : '');
  }

  function renderReadout(f) {
    var body = {};
    (f.body || []).forEach(function (b) { body[b.n] = b; });
    var hip = body.hip || { y: 0.52 };
    var tr = f.trail || [];
    var hEnd = tr.length ? tr[tr.length - 1][0] : 0.5;
    var sEnd = tr.length ? tr[tr.length - 1][1] : 0;

    var items = [
      ['相位', (f.cycle.phase * 100).toFixed(0), '%'],
      ['周期', f.cycle.cycle_s.toFixed(2), 's'],
      ['起伏高度', (hEnd * 100).toFixed(0), '%'],
      ['前后位移', (sEnd * 100).toFixed(0), '%'],
      ['髋部高度', (hip.y * 100).toFixed(0), 'cm'],
      ['动作强度', f.motion.toFixed(2), '']
    ];
    var html = '';
    items.forEach(function (it) {
      html += '<div class="ro-item"><span class="ro-k">' + it[0] + '</span>' +
              '<span class="ro-v">' + it[1] + '<small>' + it[2] + '</small></span></div>';
    });
    $('readout').innerHTML = html;
  }

  function renderCard(f) {
    var sm = f.summary || {};
    var ring = $('score-ring');
    var color = sm.score >= 82 ? COL.ok : (sm.score >= 58 ? COL.warn : COL.danger);
    ring.style.setProperty('--pct', sm.score || 0);
    ring.style.setProperty('--ring', color);
    $('total-score').textContent = sm.score != null ? sm.score : '--';

    $('ath-name').textContent = f.athlete.name;
    $('ath-sub').textContent = f.athlete.role + ' · ' + f.athlete.team;

    var b = '<span class="hot">' + f.athlete.stroke_cn + '</span>';
    b += '<span>' + f.scene.name + '</span>';
    if (sm.bad > 0) b += '<span class="bad">' + sm.bad + ' 项待干预</span>';
    if (sm.warn > 0) b += '<span class="warn">' + sm.warn + ' 项关注</span>';
    $('ath-badges').innerHTML = b;

    $('phase-tag').textContent = '相位 ' + (f.cycle.phase * 100).toFixed(0) + '%';
    $('motion-val').textContent = f.motion.toFixed(2);
    $('motion-fill').style.width = (f.motion * 100).toFixed(0) + '%';
    $('subj-name').textContent = f.athlete.name;
    $('subj-role').textContent = f.athlete.role + ' · ' + f.athlete.stroke_cn;
    $('subj-avatar').textContent = f.athlete.name.charAt(0);
    if (f.scene) {
      $('brand-sub').textContent = (VARIANT === 'retest' ? '复测 · ' : '') + f.scene.region + ' · ' + f.scene.camera + ' · ' + f.scene.device;
      $('scene-tag').textContent = f.scene.name;
    }
    if (f.uav && $('hud-tele')) {
      $('hud-tele').textContent =
        'ALT ' + f.uav.alt_m.toFixed(2) + 'm · PITCH ' + f.uav.pitch_deg.toFixed(0) + '° · BAT ' +
        f.uav.battery.toFixed(0) + '% · LINK ' + f.uav.signal + '%';
    }
  }

  function render(f) {
    S.prevBody = S.curBody || f.body;
    S.curBody = f.body;
    S.frame = f;
    S.recvAt = performance.now();
    renderCard(f);
    renderReport(f);
    renderNorms(f.norms || []);
    renderJoints(f.joints || []);
    if (f.line_eval) renderLineEval(f.line_eval);
    if (f.muscles) renderMuscles(f.muscles);
    if (f.grade) renderGrade(f.grade);
    if (f.assessment) renderAssessment(f.assessment);
    renderStatus(f);
    renderMetrics(f.metrics);
    renderDiagnoses(f.diagnoses);
    renderReadout(f);
  }

  /* ===================== 连接 ===================== */

  function setConn(state, txt) {
    var el = $('conn');
    el.className = 'conn' + (state ? ' ' + state : '');
    el.querySelector('span').textContent = txt;
  }

  function connect() {
    if (S.es) { S.es.close(); S.es = null; }
    setConn('', '连接中');
    var es = new EventSource(apiUrl('/api/live/stream'));
    S.es = es;
    es.onopen = function () { setConn('ok', '实时'); };
    es.onmessage = function (ev) {
      var f;
      try { f = JSON.parse(ev.data); } catch (e) { return; }
      if (f && f.type === 'live') { S.lastMsg = Date.now(); render(f); }
    };
    es.onerror = function () { setConn('bad', '重连中'); };
    startPollFallback();
  }

  /* 部分公网穿透会缓冲 SSE 流，页面会一直停在空白；这里用轮询兜底 */
  function startPollFallback() {
    if (S.pollTimer) return;
    S.pollTimer = setInterval(function () {
      if (Date.now() - (S.lastMsg || 0) < 4000) return;
      fetch(apiUrl('/api/live'), { cache: 'no-store' })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (f) {
          if (f && f.type === 'live') {
            S.lastMsg = Date.now();
            render(f);
            setConn('ok', '实时 · 轮询');
          }
        })
        .catch(function () { setConn('bad', '重连中'); });
    }, 1200);
  }

  /* ===================== 静态回放（纯前端托管版） ===================== */
  /* 公网静态版没有后端进程：整段划水周期已导出为 data/live-<variant>.json，
     按 20 Hz 顺序循环播放，指标 / 诊断 / 评估全部来自同一套 Python 模型。
     起伏轨迹与相位按公式实时重算，循环处不会跳变。 */

  var REPLAY = { frames: null, i: 0, t: 0, timer: null, dt: 0.05, cycle: 1.72 };

  function trailAt(t) {
    var out = [];
    for (var k = 129; k >= 0; k--) {
      var p = ((t - k * REPLAY.dt) / REPLAY.cycle) % 1;
      if (p < 0) { p += 1; }
      out.push([
        Math.round((0.5 + 0.34 * Math.cos(2 * Math.PI * (p - 0.32))) * 1000) / 1000,
        Math.round((0.42 * Math.sin(2 * Math.PI * (p - 0.55))) * 1000) / 1000
      ]);
    }
    return out;
  }

  function stepReplay() {
    if (!REPLAY.frames) { return; }
    var f = REPLAY.frames[REPLAY.i];
    REPLAY.i = (REPLAY.i + 1) % REPLAY.frames.length;
    REPLAY.t += REPLAY.dt;
    var ph = (REPLAY.t / REPLAY.cycle) % 1;
    if (f.cycle) { f.cycle.phase = ph; }
    f.trail = trailAt(REPLAY.t);
    render(f);
  }

  function loadStatic() {
    setConn('', '加载中');
    fetch('data/live-' + VARIANT + '.json', { cache: 'no-store' })
      .then(function (r) {
        if (!r.ok) { throw new Error('http ' + r.status); }
        return r.json();
      })
      .then(function (d) {
        if (!d || !d.frames || !d.frames.length) { throw new Error('数据为空'); }
        REPLAY.frames = d.frames;
        REPLAY.dt = d.dt || 0.05;
        REPLAY.cycle = d.cycle_s || 1.72;
        REPLAY.i = 0;
        REPLAY.t = 0;
        stepReplay();
        setConn('ok', '演示回放');
        if (REPLAY.timer) { clearInterval(REPLAY.timer); }
        REPLAY.timer = setInterval(stepReplay, REPLAY.dt * 1000);
      })
      .catch(function (e) {
        console.warn('静态数据加载失败，回退在线接口', e);
        setConn('bad', '数据缺失');
        connect();
      });
  }

  /* ===================== 交互 ===================== */

  function bindInteractions() {
    var wrap = $('space-wrap');
    var dragging = false, lx = 0, ly = 0;

    wrap.addEventListener('mousedown', function (e) {
      if (e.target.tagName === 'BUTTON') return;
      dragging = true;
      lx = e.clientX; ly = e.clientY;
      wrap.classList.add('dragging');
    });
    window.addEventListener('mousemove', function (e) {
      if (!dragging) return;
      var dx = e.clientX - lx, dy = e.clientY - ly;
      lx = e.clientX; ly = e.clientY;
      CAM.yaw = Math.max(-0.85, Math.min(0.85, CAM.yaw + dx * 0.0035));
      CAM.tilt = Math.max(0.08, Math.min(0.60, CAM.tilt + dy * 0.0022));
    });
    window.addEventListener('mouseup', function () {
      dragging = false;
      wrap.classList.remove('dragging');
    });

    wrap.addEventListener('wheel', function (e) {
      e.preventDefault();
      CAM.f = Math.max(430, Math.min(1400, CAM.f - e.deltaY * 0.55));
    }, { passive: false });

    wrap.addEventListener('dblclick', function () {
      CAM.yaw = CAM0.yaw; CAM.tilt = CAM0.tilt; CAM.f = CAM0.f;
    });
    $('reset-view').addEventListener('click', function () {
      CAM.yaw = CAM0.yaw; CAM.tilt = CAM0.tilt; CAM.f = CAM0.f;
    });

    // 视频画面：拖动移动骨架、滚轮缩放、双击复位——把骨架对准画面里的人
    var vwrap = $('stage-wrap');
    if (vwrap) {
      var vDrag = false, vx = 0, vy = 0, moved = false, hadAlign = (Math.abs(S.align.dx) + Math.abs(S.align.dy) > 0.002 || S.align.sc !== 1);
      vwrap.addEventListener('mousedown', function (e) {
        if (e.target.tagName === 'BUTTON') return;
        vDrag = true; moved = false; vx = e.clientX; vy = e.clientY;
        vwrap.classList.add('dragging');
      });
      window.addEventListener('mousemove', function (e) {
        if (!vDrag) return;
        var dx = e.clientX - vx, dy = e.clientY - vy;
        if (Math.abs(dx) + Math.abs(dy) > 1) moved = true;
        vx = e.clientX; vy = e.clientY;
        var r = vwrap.getBoundingClientRect();
        S.align.dx += dx / Math.max(1, r.width);
        S.align.dy += dy / Math.max(1, r.height);
      });
      window.addEventListener('mouseup', function () {
        if (!vDrag) return;
        vDrag = false;
        vwrap.classList.remove('dragging');
        if (moved) {
          saveAlign();
          hadAlign = true;
          if ($('tool-note')) {
            $('tool-note').textContent = '骨架已对准：偏移 X ' + (S.align.dx * 100).toFixed(0) + '% · Y ' +
              (S.align.dy * 100).toFixed(0) + '% · 缩放 ' + S.align.sc.toFixed(2) + '×（双击画面复位）';
          }
        }
      });
      vwrap.addEventListener('wheel', function (e) {
        e.preventDefault();
        S.align.sc = Math.max(0.5, Math.min(2.4, S.align.sc * (e.deltaY > 0 ? 0.94 : 1.06)));
        saveAlign();
      }, { passive: false });
      vwrap.addEventListener('dblclick', function () {
        S.align.dx = 0; S.align.dy = 0; S.align.sc = 1;
        saveAlign();
        if ($('tool-note')) $('tool-note').textContent = '骨架已复位到默认对位。';
      });
      if (!hadAlign && $('pose-hint')) {
        setTimeout(function () { if ($('pose-hint')) $('pose-hint').classList.add('hide'); }, 9000);
      }
    }

    // 图层开关
    document.querySelectorAll('#view-tabs button').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var k = btn.dataset.view;
        S.show[k] = !S.show[k];
        btn.classList.toggle('active', S.show[k]);
      });
    });

    // 视频源：拍摄 / 导入
    $('cam-btn').addEventListener('click', function () {
      if (S.srcMode === 'live') { stopShoot('已断开本机拍摄，回到演示数据。'); return; }
      startShoot();
    });

    if ($('btn-shoot')) {
      $('btn-shoot').addEventListener('click', function () {
        if (S.srcMode === 'live') { stopShoot('已停止拍摄，回到演示数据。'); return; }
        startShoot();
      });
    }
    if ($('btn-import')) {
      // 主动触发 file input：部分浏览器（含内置浏览器）不会把 <label> 的点击转发给 input
      $('btn-import').addEventListener('click', function (e) {
        var inp = $('file-video');
        if (!inp) return;
        e.preventDefault();
        inp.click();
        if ($('tool-note')) {
          $('tool-note').textContent = '已打开文件选择框：选一个 mp4 / webm 视频（H.264 编码最稳，iPhone 默认的 HEVC 可能解不了）；' +
            '不想选文件的话，也可以把视频直接拖到上方画面里松手。';
        }
      });
      $('btn-import').addEventListener('keydown', function (e) {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          if ($('file-video')) $('file-video').click();
        }
      });
    }
    if ($('file-video')) {
      $('file-video').addEventListener('change', function () {
        var f = this.files && this.files[0];
        if (f) loadVideoFile(f);
        this.value = '';
      });
    }

    // 拖拽导入：把视频文件直接拖到画面里（文件选择框打不开时最可靠的通道）
    var dropZone = $('stage-wrap');
    if (dropZone) {
      ['dragenter', 'dragover'].forEach(function (ev) {
        dropZone.addEventListener(ev, function (e) {
          e.preventDefault();
          e.stopPropagation();
          dropZone.classList.add('drop-hot');
        });
      });
      dropZone.addEventListener('dragleave', function (e) {
        if (e.relatedTarget && dropZone.contains(e.relatedTarget)) return;
        dropZone.classList.remove('drop-hot');
      });
      dropZone.addEventListener('drop', function (e) {
        e.preventDefault();
        e.stopPropagation();
        dropZone.classList.remove('drop-hot');
        var dt = e.dataTransfer;
        var f = dt && dt.files && dt.files[0];
        if (f) {
          loadVideoFile(f);
        } else if ($('tool-note')) {
          $('tool-note').textContent = '没拿到文件：请从文件夹里把视频文件直接拖到这块画面上再松手。';
        }
      });
    }

    // 拖拽视频到画面区直接导入
    var card = document.querySelector('.video-card');
    if (card) {
      ['dragenter', 'dragover'].forEach(function (ev) {
        card.addEventListener(ev, function (e) {
          e.preventDefault();
          e.stopPropagation();
          card.classList.add('drop-hot');
        });
      });
      ['dragleave', 'drop'].forEach(function (ev) {
        card.addEventListener(ev, function (e) {
          e.preventDefault();
          e.stopPropagation();
          card.classList.remove('drop-hot');
        });
      });
      card.addEventListener('drop', function (e) {
        var dt = e.dataTransfer;
        var f = dt && dt.files && dt.files[0];
        if (f) loadVideoFile(f);
      });
    }
    if ($('pl-track')) {
      $('pl-track').addEventListener('click', function (e) {
        if (S.srcMode !== 'file' || !camEl || !isFinite(camEl.duration) || !camEl.duration) return;
        var r = this.getBoundingClientRect();
        var ratio = Math.min(1, Math.max(0, (e.clientX - r.left) / r.width));
        camEl.currentTime = ratio * camEl.duration;
      });
    }

    // 提示语自动淡出
    setTimeout(function () { $('stage-hint').classList.add('hide'); }, 6000);

    // 播放器：暂停时冻结相位外推
    $('pl-btn').addEventListener('click', function () {
      S.paused = !S.paused;
      this.classList.toggle('paused', S.paused);
    });

    // 采集操作：给出可读反馈
    var note = $('tool-note');
    var flash = function (btn, txt) {
      btn.classList.add('busy');
      setTimeout(function () { btn.classList.remove('busy'); }, 900);
      if (txt && note) note.textContent = txt;
    };
    $('btn-now').addEventListener('click', function () {
      var rp = (S.frame && S.frame.report) || {};
      flash(this, '已分析当前画面 · ' + (rp.points || 33) + ' 点骨架 · 规范度 ' +
        (rp.norm_score != null ? rp.norm_score : '--') + ' 分 · 综合 ' +
        (rp.score != null ? rp.score : '--') + ' 分');
    });
    $('btn-all').addEventListener('click', function () {
      var rp = (S.frame && S.frame.report) || {};
      flash(this, '整段分析完成 · 有效帧 ' + (rp.valid_frames || 0) + ' · 完成 ' +
        (rp.reps || 0) + ' 次 · 关键点 ' + (rp.points || 33) + ' 点');
    });
    $('btn-demo').addEventListener('click', function () {
      flash(this, '已切换为演示数据：蓝天 · 蛙泳陆上模拟 · 无人机 UAV-01 3D 重建');
    });
    $('btn-help').addEventListener('click', function () {
      flash(this, '说明：整段分析先识别动作再分段评分；单画面分析只做姿态力线与关节角度，可回看任意时刻。');
    });
    if ($('btn-upload')) {
      $('btn-upload').addEventListener('click', function () {
        if ($('file-video')) $('file-video').click();
      });
    }

    // 底部操作条
    $('btn-shot').addEventListener('click', function () {
      var cv = $('stage');
      if (!cv) return;
      var url = cv.toDataURL('image/png');
      var a = document.createElement('a');
      a.href = url;
      a.download = '蓝天-姿态截图-' + new Date().toISOString().slice(0, 19).replace(/[:T]/g, '') + '.png';
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      flash(this, '已保存当前画面截图（含骨架与角度标注）');
    });

    $('btn-print').addEventListener('click', function () {
      flash(this, '正在生成可打印报告 ...');
      setTimeout(function () { window.print(); }, 260);
    });

    $('btn-again').addEventListener('click', function () {
      var btn = this;
      btn.classList.add('busy');
      fetch('/api/reset', { method: 'POST' })
        .then(function () { return fetch(apiUrl('/api/live')); })
        .then(function (r) { return r.json(); })
        .then(function (f) {
          if (f && f.type === 'live') render(f);
          if (note) note.textContent = '已重置本场：从第 0 秒重新采集，可对比下一段的力线与对称性。';
        })
        .catch(function () { if (note) note.textContent = '重置失败，请确认服务仍在运行。'; })
        .finally(function () { setTimeout(function () { btn.classList.remove('busy'); }, 700); });
    });
  }

  /* ---- 视频源管理：演示数据 / 本机拍摄 / 导入视频 ---- */

  function setSrcUI(mode) {
    var map = {
      sim: { chip: '无人机 3D 信号', hud: 'UAV-01 · 3D 重建', mode: '演示数据' },
      live: { chip: '本机拍摄', hud: 'UAV-01 · 本机拍摄', mode: '实时拍摄' },
      file: { chip: '本地视频', hud: 'UAV-01 · 视频回放', mode: '导入视频' }
    };
    var m = map[mode] || map.sim;
    var chip = $('src-chip');
    if (chip) {
      chip.classList.toggle('live', mode !== 'sim');
      var sp = chip.querySelector('span');
      if (sp) sp.textContent = m.chip;
    }
    if ($('hud-cam')) $('hud-cam').textContent = m.hud;
    if ($('src-mode')) $('src-mode').textContent = m.mode;
    var b = $('btn-shoot');
    if (b) {
      b.classList.toggle('active', mode === 'live');
      b.innerHTML = mode === 'live' ? '<i></i>停止拍摄' : '<i></i>视频拍摄';
    }
    if ($('cam-btn')) $('cam-btn').textContent = mode === 'live' ? '断开图传' : '接入图传';
    if ($('hud-rec')) $('hud-rec').style.opacity = mode === 'sim' ? '.4' : '1';
    if ($('pl-track')) $('pl-track').style.cursor = mode === 'file' ? 'pointer' : 'default';
  }

  function releaseStream() {
    if (camEl.srcObject) {
      camEl.srcObject.getTracks().forEach(function (t) { t.stop(); });
      camEl.srcObject = null;
    }
  }

  function releaseFile() {
    if (S.fileUrl) {
      try { URL.revokeObjectURL(S.fileUrl); } catch (e) {}
      S.fileUrl = null;
    }
    if (S.srcMode === 'file') {
      camEl.removeAttribute('src');
      try { camEl.load(); } catch (e) {}
    }
  }

  function startShoot() {
    var note = $('tool-note');
    if (!window.isSecureContext) {
      if (note) {
        note.innerHTML = '当前地址 <b>' + location.host + '</b> 不是安全上下文，浏览器会拦掉摄像头。' +
          '请改用 <b>https</b> 地址（或本机 http://127.0.0.1）打开以调用摄像头；「视频导入」不受此限制。';
      }
      return;
    }
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      if (note) note.textContent = '当前浏览器不支持摄像头采集（getUserMedia 不可用）。';
      return;
    }
    var btn = $('btn-shoot');
    if (window.LYPose) { window.LYPose.load(); }
    if (btn) btn.classList.add('busy');
    releaseFile();
    if (S.srcMode === 'file') S.srcMode = 'sim';
    S.camOn = false;
    setSrcUI(S.srcMode);
    if (note) note.textContent = '正在请求摄像头权限 … 请在浏览器弹出的提示里选择「允许使用摄像头」。';
    var settled = false;
    var timer = setTimeout(function () {
      if (!settled && note) {
        note.textContent = '仍在等待摄像头授权：点地址栏的摄像头图标选择「允许」；若这台设备没有摄像头，请改用「视频导入」。';
      }
    }, 8000);
    navigator.mediaDevices.getUserMedia({ video: { width: 1280, height: 720 }, audio: false })
      .then(function (stream) {
        settled = true;
        clearTimeout(timer);
        camEl.muted = true;
        camEl.loop = false;
        camEl.srcObject = stream;
        var p = camEl.play();
        if (p && p.catch) p.catch(function () {});
        S.camOn = true;
        S.srcMode = 'live';
        setSrcUI('live');
        if (note) {
          note.textContent = '正在拍摄 · 本机摄像头 1280×720 · 画面已叠加 33 点骨架与关节角度标注；' +
            '再点一次「停止拍摄」结束，或点「视频导入」切到本地文件。';
        }
      })
      .catch(function (err) {
        settled = true;
        clearTimeout(timer);
        var t = '无法打开摄像头：';
        if (err && err.name === 'NotAllowedError') t += '浏览器未授权，请点地址栏的摄像头图标允许后重试';
        else if (err && err.name === 'NotFoundError') t += '没有找到可用摄像头设备';
        else if (err && (err.name === 'NotSupportedError' || err.name === 'OverconstrainedError' || /not supported/i.test(err.message || ''))) {
          t += '当前浏览器环境没有提供摄像头（内置浏览器内核通常不支持采集），请用 Chrome / Edge 打开本页拍摄，或改用「视频导入」';
        } else t += (err && err.message) || '未知错误';
        if (note) note.textContent = t;
        S.camOn = false;
        if (S.srcMode === 'live') S.srcMode = 'sim';
        setSrcUI(S.srcMode);
      })
      .finally(function () { if (btn) btn.classList.remove('busy'); });
  }

  function stopShoot(msg) {
    releaseStream();
    if (S.srcMode === 'live') S.srcMode = 'sim';
    S.camOn = (S.srcMode === 'file');
    setSrcUI(S.srcMode);
    if (msg && $('tool-note')) $('tool-note').textContent = msg;
  }

  function loadVideoFile(file) {
    var note = $('tool-note');
    var mb = file.size / 1048576;
    var name = file.name || '未命名视频';

    if (file.type && file.type.indexOf('video') !== 0 && !/\.(mp4|webm|mov|m4v|avi|mkv|ogv)$/i.test(name)) {
      if (note) note.textContent = '这不是视频文件（' + (file.type || '未知类型') + '）：请选择 mp4 / webm / mov 等视频。';
      return;
    }
    if (mb > 1200) {
      if (note) note.textContent = '文件过大（' + mb.toFixed(0) + ' MB）：浏览器解码会失败，请先用工具压到 1 GB 以内再导入。';
      return;
    }
    if (window.LYPose) { window.LYPose.load(); }

    releaseStream();
    releaseFile();
    if (note) note.textContent = '正在载入：' + name + ' · ' + mb.toFixed(1) + ' MB …（大文件需要几秒）';

    S.fileUrl = URL.createObjectURL(file);
    S.fileName = name;
    camEl.srcObject = null;
    camEl.loop = true;
    camEl.muted = true;
    camEl.src = S.fileUrl;
    var p = camEl.play();
    if (p && p.catch) p.catch(function () {});
    S.camOn = true;
    S.srcMode = 'file';
    setSrcUI('file');

    var done = false;
    var guard = setTimeout(function () {
      if (done) return;
      if (camEl.readyState < 2) {
        if (note) {
          note.textContent = '「' + name + '」解码超时：可能是 H.265/HEVC 或浏览器不支持的封装格式。' +
            '请用 H.264 的 mp4 或 webm 重新导出后再导入。';
        }
        S.camOn = false;
        S.srcMode = 'sim';
        setSrcUI('sim');
      }
    }, 6000);

    camEl.onloadedmetadata = function () {
      done = true;
      clearTimeout(guard);
      var d = isFinite(camEl.duration) ? camEl.duration.toFixed(1) + ' s' : '时长未知';
      if (note) {
        note.textContent = '已导入：' + name + ' · ' + d + ' · ' + mb.toFixed(1) +
          ' MB · ' + (camEl.videoWidth || '?') + '×' + (camEl.videoHeight || '?') +
          ' · 循环播放，画面叠加 33 点骨架与关节角度；点进度条可定位任意时刻。';
      }
    };
    camEl.onerror = function () {
      done = true;
      clearTimeout(guard);
      var code = camEl.error && camEl.error.code;
      var why = code === 4 ? '编码格式不支持（常见于 iPhone 的 HEVC/H.265、或 mkv/avi 封装）'
        : code === 3 ? '视频数据损坏'
          : code === 2 ? '读取文件时网络/本地错误'
            : '浏览器无法解码';
      if (note) note.textContent = '导入失败：' + why + '。请导出为 H.264 编码的 mp4（或 webm）后重试。';
      S.camOn = false;
      S.srcMode = 'sim';
      setSrcUI('sim');
    };
  }

  function startCam() { startShoot(); }
  function stopCam() { stopShoot('已断开本机拍摄，回到演示数据。'); }

  /* ===================== 启动 ===================== */

  function clock() {
    var d = new Date();
    var p = function (x) { return x < 10 ? '0' + x : '' + x; };
    $('clock').textContent = p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
  }

  clock();
  setInterval(clock, 1000);
  bindInteractions();
  if (window.LY_STATIC) { loadStatic(); } else { connect(); }

  // 姿态模型的 24MB 运行时改成按需加载：不点「视频拍摄 / 视频导入」就不下载，
  // 手机打开页面可以立刻出画面（见 startShoot / loadVideoFile 里的 LYPose.load()）。
  requestAnimationFrame(loop);
})();
