// 金额统一整数分：19900 -> ¥199；19950 -> ¥199.50；null -> 价格未知
function fenToYuan(fen) {
  if (fen === null || fen === undefined || fen === '') return '价格未知';
  const n = Number(fen);
  if (!Number.isFinite(n) || n < 0) return '价格未知';
  const yuan = n / 100;
  return '¥' + (Number.isInteger(yuan) ? String(yuan) : yuan.toFixed(2));
}

// 输入框金额（元，字符串）转整数分；空或非法返回 null
function yuanToFen(text) {
  if (text === null || text === undefined) return null;
  const s = String(text).trim();
  if (!s) return null;
  const n = Number(s);
  if (!Number.isFinite(n) || n < 0) return null;
  return Math.round(n * 100);
}

const STATUS_LABEL = {
  pending_verify: '📦 待收货核验',
  active: '🔥 常穿主力',
  idle: '🕸️ 吃灰闲置',
  returned: '🔙 已退货',
  archived: '🗃️ 已归档',
};

const CATEGORY_LABEL = {
  top: '上装',
  bottom: '下装',
  outer: '外套',
  dress: '连衣裙',
  shoes_acc: '鞋履配饰',
};

const VERDICT_BADGE = {
  buy: { label: '值得入手', tone: 'green' },
  caution: { label: '谨慎考虑', tone: 'amber' },
  run: { label: '建议拔草', tone: 'red' },
  all_run: { label: '全员劝退', tone: 'red' },
  keep: { label: '留下', tone: 'green' },
  return: { label: '退货止损', tone: 'red' },
  rescue_ok: { label: '可以盘活', tone: 'green' },
  declutter: { label: '建议断舍离', tone: 'red' },
};

const DECISION_STATUS_LABEL = {
  pending: '待决策',
  bacao: '已拔草',
  bought: '已入手',
  kept: '已留下',
  returned: '已退货',
  return_undone: '已撤销退货',
  rescued: '已盘活',
  decluttered: '已断舍离',
  dismissed: '已忽略',
};

const MODE_LABEL = {
  single: '单件鉴款',
  pk: '多款 PK',
  rescue: '旧衣盘活',
  verify_arrival: '到货终审',
};

const PERSONA_LABEL = { spicy: '🌶️ 毒舌买手', gentle: '🌿 温和搭配' };

module.exports = {
  fenToYuan,
  yuanToFen,
  STATUS_LABEL,
  CATEGORY_LABEL,
  VERDICT_BADGE,
  DECISION_STATUS_LABEL,
  MODE_LABEL,
  PERSONA_LABEL,
};
