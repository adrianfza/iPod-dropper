/* Little illustrations of the iPod families (simplified drawings, not product photos).
   iPodArt(model) -> SVG markup.  `model` is the object the server sends:
   { family: classic|photo|video|mini|nano|other, color, special, screen } */
(function () {
  'use strict';

  var MINI = {
    silver: ['#e4e6e9', '#b9bdc4'], blue: ['#a9cdef', '#6f9fce'], pink: ['#f4bdd0', '#d98eab'],
    green: ['#c3e2a9', '#8ebc71'], gold: ['#ecd998', '#cdb05c']
  };

  function glyphs(cx, cy, r, color) {
    var a = r * 0.66, s = r * 0.13;
    var tri = function (x, y, dir) {      // small triangle pointing left/right
      return '<path d="M' + (x - dir * s) + ' ' + (y - s) + 'L' + (x + dir * s) + ' ' + y + 'L' + (x - dir * s) + ' ' + (y + s) + 'Z" fill="' + color + '"/>';
    };
    return '<g opacity=".75">' +
      '<rect x="' + (cx - s * 1.5) + '" y="' + (cy - a - 1) + '" width="' + s * 3 + '" height="1.6" rx=".8" fill="' + color + '"/>' +
      '<rect x="' + (cx - s * 1.5) + '" y="' + (cy - a + 2.6) + '" width="' + s * 3 + '" height="1.6" rx=".8" fill="' + color + '"/>' +
      tri(cx - a, cy, -1) + tri(cx - a + s * 1.6, cy, -1) +
      tri(cx + a, cy, 1) + tri(cx + a - s * 1.6, cy, 1) +
      '<path d="M' + (cx - s * 1.9) + ' ' + (cy + a - s) + 'L' + (cx - s * 1.9 + s * 1.8) + ' ' + (cy + a) + 'L' + (cx - s * 1.9) + ' ' + (cy + a + s) + 'Z" fill="' + color + '"/>' +
      '<rect x="' + (cx + s * 0.5) + '" y="' + (cy + a - s) + '" width="1.7" height="' + s * 2 + '" fill="' + color + '"/>' +
      '<rect x="' + (cx + s * 1.5) + '" y="' + (cy + a - s) + '" width="1.7" height="' + s * 2 + '" fill="' + color + '"/></g>';
  }

  function screen(id, x, y, w, h, color, mono) {
    var out = '<rect x="' + (x - 2.5) + '" y="' + (y - 2.5) + '" width="' + (w + 5) + '" height="' + (h + 5) + '" rx="6" fill="' + color.bezel + '"/>';
    if (mono) {
      out += '<rect x="' + x + '" y="' + y + '" width="' + w + '" height="' + h + '" rx="3.5" fill="url(#' + id + 'M)"/>';
      out += '<rect x="' + x + '" y="' + y + '" width="' + w + '" height="' + h * 0.22 + '" rx="3.5" fill="#1f2a1c" opacity=".22"/>';
      for (var i = 0; i < 4; i++) {
        var yy = y + h * 0.3 + i * (h * 0.17);
        if (i === 1) out += '<rect x="' + (x + 3) + '" y="' + (yy - 3) + '" width="' + (w - 6) + '" height="' + (h * 0.15) + '" rx="2" fill="#1f2a1c" opacity=".78"/>';
        out += '<rect x="' + (x + 7) + '" y="' + yy + '" width="' + (w * (i === 1 ? 0.5 : 0.36 + 0.12 * ((i * 3) % 4))) + '" height="2.4" rx="1.2" fill="' + (i === 1 ? '#cfd8c9' : '#1f2a1c') + '" opacity=".85"/>';
      }
    } else {
      out += '<rect x="' + x + '" y="' + y + '" width="' + w + '" height="' + h + '" rx="3.5" fill="url(#' + id + 'C)"/>';
      out += '<rect x="' + x + '" y="' + y + '" width="' + w + '" height="' + h * 0.2 + '" rx="3.5" fill="#fff" opacity=".16"/>';
      for (var j = 0; j < 4; j++) {
        var by = y + h * 0.3 + j * (h * 0.17);
        out += '<rect x="' + (x + 6) + '" y="' + by + '" width="' + (w * (j === 1 ? 0.62 : 0.4 + 0.1 * ((j * 3) % 4))) + '" height="3.4" rx="1.7" fill="#fff" opacity="' + (j === 1 ? 0.95 : 0.55) + '"/>';
      }
      out += '<rect x="' + (x + w - 17) + '" y="' + (y + h * 0.3 - 1) + '" width="11" height="11" rx="2.5" fill="#ffb347" opacity=".9"/>';
    }
    return out;
  }

  function device(o) {
    var id = 'g' + Math.random().toString(36).slice(2, 7);
    var cx = 60, W = o.w, H = o.h, x = cx - W / 2, y = 4;
    var wheelCy = y + H - o.wheel - 22;
    var svg = '<svg viewBox="0 0 120 200" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="' + (o.label || 'iPod') + '">' +
      '<defs>' +
      '<linearGradient id="' + id + 'b" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="' + o.body[0] + '"/><stop offset="1" stop-color="' + o.body[1] + '"/></linearGradient>' +
      '<linearGradient id="' + id + 'M" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#d4dccd"/><stop offset="1" stop-color="#bcc8b4"/></linearGradient>' +
      '<linearGradient id="' + id + 'C" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="' + o.lcd[0] + '"/><stop offset="1" stop-color="' + o.lcd[1] + '"/></linearGradient>' +
      '<filter id="' + id + 's" x="-30%" y="-300%" width="160%" height="700%"><feGaussianBlur stdDeviation="3.2"/></filter>' +
      '</defs>' +
      '<ellipse cx="60" cy="195" rx="' + (W * 0.42) + '" ry="3.4" fill="#000" opacity=".28" filter="url(#' + id + 's)"/>' +
      '<rect x="' + x + '" y="' + y + '" width="' + W + '" height="' + H + '" rx="' + o.r + '" fill="url(#' + id + 'b)" stroke="' + o.edge + '" stroke-width="1"/>' +
      '<rect x="' + (x + 1.6) + '" y="' + (y + 1.6) + '" width="' + (W - 3.2) + '" height="' + (H - 3.2) + '" rx="' + (o.r - 1.6) + '" fill="none" stroke="#fff" stroke-opacity="' + o.shine + '"/>' +
      screen(id, cx - o.sw / 2, y + o.sy, o.sw, o.sh, { bezel: o.bezel }, o.mono) +
      '<circle cx="' + cx + '" cy="' + wheelCy + '" r="' + o.wheel + '" fill="' + o.wheelFill + '" stroke="' + o.wheelEdge + '" stroke-width="1"/>' +
      '<circle cx="' + cx + '" cy="' + wheelCy + '" r="' + o.wheel * 0.37 + '" fill="' + o.center + '" stroke="' + o.wheelEdge + '" stroke-width=".8"/>' +
      glyphs(cx, wheelCy, o.wheel, o.glyph) +
      '</svg>';
    return svg;
  }

  var WHITE = { body: ['#fdfdfd', '#e8e8eb'], edge: 'rgba(0,0,0,.2)', shine: .9, bezel: '#4a4a4d', wheelFill: '#ececef', wheelEdge: 'rgba(0,0,0,.14)', center: '#f9f9fb', glyph: '#8a8a90' };
  var BLACK = { body: ['#3a3a3d', '#1b1b1d'], edge: 'rgba(0,0,0,.6)', shine: .14, bezel: '#0c0c0d', wheelFill: '#2b2b2e', wheelEdge: 'rgba(255,255,255,.08)', center: '#38383b', glyph: '#a9a9af' };
  var RED = { wheelFill: '#b3162c', wheelEdge: 'rgba(0,0,0,.25)', center: '#c01f35', glyph: '#f6c3ca' };

  function merge(a, b) { var o = {}, k; for (k in a) o[k] = a[k]; for (k in b) o[k] = b[k]; return o; }

  window.iPodArt = function (m) {
    m = m || {};
    var black = m.color === 'black';
    var base = merge(black ? BLACK : WHITE, m.special === 'U2' ? RED : {});
    var color = m.screen === 'color';
    var lcd = ['#3f8cf0', '#1b4aa8'];
    var o;
    switch (m.family) {
      case 'mini': {
        var c = MINI[m.color] || MINI.silver;
        o = merge(WHITE, { body: c, edge: 'rgba(0,0,0,.22)', shine: .5, wheelFill: 'rgba(255,255,255,.55)', center: 'rgba(255,255,255,.8)', glyph: '#7d8087', w: 84, h: 176, r: 17, sw: 60, sh: 44, sy: 17, wheel: 33, mono: true, lcd: lcd });
        break;
      }
      case 'video':
        o = merge(base, { w: 100, h: 190, r: 14, sw: 80, sh: 60, sy: 16, wheel: 34, mono: false, lcd: ['#35c0a5', '#1f6f9f'] });
        break;
      case 'nano':
        o = merge(base, { w: 66, h: 182, r: 11, sw: 50, sh: 46, sy: 16, wheel: 27, mono: false, lcd: ['#f1a43a', '#d6531f'] });
        break;
      case 'photo':
        o = merge(base, { w: 100, h: 184, r: 14, sw: 76, sh: 58, sy: 16, wheel: 38, mono: false, lcd: lcd });
        break;
      default:
        o = merge(base, { w: 100, h: 184, r: 14, sw: 76, sh: 56, sy: 16, wheel: 38, mono: !color, lcd: lcd });
    }
    o.label = m.summary || 'iPod';
    return device(o);
  };
})();
