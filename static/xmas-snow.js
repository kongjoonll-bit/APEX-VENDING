(function(){
  if (!document.body.classList.contains('xmas')) return;
  if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  var c = document.createElement('canvas');
  c.id = 'xmasSnow';
  c.style.cssText = 'position:fixed;inset:0;width:100%;height:100%;pointer-events:none;z-index:3';
  document.body.appendChild(c);
  var ctx = c.getContext('2d'), W = 0, H = 0, flakes = [], raf = null, t = 0;

  function resize(){ W = c.width = window.innerWidth; H = c.height = window.innerHeight; }
  function make(){
    var n = Math.min(90, Math.max(28, Math.round(window.innerWidth / 14)));
    flakes = [];
    for (var i = 0; i < n; i++) {
      flakes.push({
        x: Math.random() * W,
        y: Math.random() * H,
        r: 1 + Math.random() * 2.6,
        s: 0.35 + Math.random() * 1.15,
        d: Math.random() * Math.PI * 2,
        o: 0.35 + Math.random() * 0.55
      });
    }
  }
  resize(); make();

  var rt = null;
  window.addEventListener('resize', function(){
    clearTimeout(rt);
    rt = setTimeout(function(){ resize(); make(); }, 180);
  }, {passive:true});

  function draw(){
    ctx.clearRect(0, 0, W, H);
    t += 0.008;
    for (var i = 0; i < flakes.length; i++) {
      var f = flakes[i];
      f.y += f.s;
      f.x += Math.sin(t * 1.4 + f.d) * 0.6;
      f.d += 0.004;
      if (f.y > H + 8) { f.y = -8; f.x = Math.random() * W; }
      if (f.x < -8) f.x = W + 8; else if (f.x > W + 8) f.x = -8;
      ctx.beginPath();
      ctx.arc(f.x, f.y, f.r, 0, 6.2832);
      ctx.fillStyle = 'rgba(255,255,255,' + f.o + ')';
      ctx.fill();
    }
    raf = requestAnimationFrame(draw);
  }
  draw();

  document.addEventListener('visibilitychange', function(){
    if (document.hidden) { if (raf) cancelAnimationFrame(raf); raf = null; }
    else if (!raf) { draw(); }
  });
})();
