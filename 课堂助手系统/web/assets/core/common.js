function qs(name) {
  return new URLSearchParams(location.search).get(name) || '';
}

function wsBase() {
  return (location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host;
}

function esc(s) {
  return (s || '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
}

function fmtClock(sec) {
  const s = Math.max(0, Math.round(sec || 0));
  return `${String(Math.floor(s / 60)).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`;
}

function kindLabel(kinds) {
  const map = {
    definition: '定义', formula: '公式', exam: '考点', homework: '作业',
    rule: '要点', emphasis: '重点', number: '数据', example: '例子',
    step: '步骤', normal: '讲述', filler: '口语',
  };
  const order = ['exam', 'homework', 'definition', 'formula', 'rule', 'emphasis', 'number', 'example', 'step', 'normal'];
  for (const k of order) if (kinds.includes(k)) return map[k];
  return '讲述';
}

window.U = { qs, wsBase, esc, fmtClock, kindLabel };
