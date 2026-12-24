/* 本地姿态检测：MediaPipe PoseLandmarker（33 点，单帧单人的归一化关键点）
 * 完全离线：运行时与模型都在 /vendor 下，不依赖任何外网 CDN。 */
(function () {
  var P = {
    ready: false,
    loading: false,
    err: null,
    delegate: '',
    landmarks: null,
    lastAt: 0,
    missed: 0
  };

  var landmarker = null;

  /* 站点可能被部署在子路径下（例如 GitHub Pages 的 /仓库名/web/），
     所以 vendor 一律按「当前页面所在目录」解析，不能用 /vendor 这种站根绝对路径。 */
  var BASE = (function () {
    var p = location.pathname || '/';
    var i = p.lastIndexOf('/');
    return i < 0 ? '/' : p.slice(0, i + 1);
  })();

  function create(fs, mod, delegate) {
    return mod.PoseLandmarker.createFromOptions(fs, {
      baseOptions: {
        modelAssetPath: BASE + 'vendor/pose_landmarker_lite.task',
        delegate: delegate
      },
      runningMode: 'VIDEO',
      numPoses: 1,
      minPoseDetectionConfidence: 0.30,
      minPosePresenceConfidence: 0.30,
      minTrackingConfidence: 0.30
    });
  }

  function load() {
    if (P.ready || P.loading) return;
    P.loading = true;
    import(BASE + 'vendor/vision_bundle.mjs')
      .then(function (mod) {
        return mod.FilesetResolver.forVisionTasks(BASE + 'vendor/wasm').then(function (fs) {
          // 先试 GPU，失败回退 CPU（老显卡 / 远程桌面常见）
          return create(fs, mod, 'GPU')
            .then(function (lm) { P.delegate = 'GPU'; return lm; })
            .catch(function () {
              return create(fs, mod, 'CPU').then(function (lm) { P.delegate = 'CPU'; return lm; });
            });
        });
      })
      .then(function (lm) {
        landmarker = lm;
        P.ready = true;
        P.loading = false;
        if (window.console) console.info('[pose] ready · ' + P.delegate);
      })
      .catch(function (e) {
        P.loading = false;
        P.err = (e && e.message) || String(e);
        if (window.console) console.warn('[pose] load failed', e);
      });
  }

  function detect(source, nowMs) {
    if (!P.ready || !landmarker || !source) return P.landmarks;
    var w = source.videoWidth || source.width;
    var h = source.videoHeight || source.height;
    if (!w || !h) return P.landmarks;
    try {
      var res = landmarker.detectForVideo(source, nowMs);
      var lms = res && res.landmarks && res.landmarks[0];
      if (lms && lms.length >= 33) {
        P.landmarks = lms;
        P.lastAt = nowMs;
        P.missed = 0;
      } else {
        P.missed++;
        if (P.missed > 15) P.landmarks = null;
      }
    } catch (e) {
      P.missed++;
      if (P.missed === 3 && window.console) console.warn('[pose] detect failed', e);
    }
    return P.landmarks;
  }

  window.LYPose = { state: P, load: load, detect: detect };
})();
