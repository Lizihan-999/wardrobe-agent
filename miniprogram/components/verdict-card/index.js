const api = require('../../utils/api');
const { fenToYuan, VERDICT_BADGE } = require('../../utils/format');

const RISK_LABEL = { high: '高', medium: '中', low: '低' };

Component({
  properties: {
    card: { type: Object, value: null },
    updated: { type: Boolean, value: false },
  },

  data: {
    badge: null,
    oneLiner: '',
    priceText: '',
    risk: '',
    radar: [],
    sizeAdvice: null,
    hasSize: false,
    missing: [],
    match: null,
    pk: null,
    pitfalls: [],
  },

  observers: {
    card(card) {
      this.decorate(card || null);
    },
  },

  lifetimes: {
    attached() {
      this.decorate(this.properties.card);
    },
  },

  methods: {
    decorate(card) {
      if (!card) {
        this.setData({ badge: null, oneLiner: '', priceText: '', risk: '', radar: [], sizeAdvice: null, hasSize: false, missing: [], match: null, pk: null, pitfalls: [] });
        return;
      }
      const badge = VERDICT_BADGE[card.verdict] || { label: card.verdict || '未知', tone: 'amber' };
      const sizeAdvice = card.size_advice || null;
      const radar = (card.deception_radar || []).map((r) => ({
        dimension: r.dimension,
        detail: r.detail,
        tone: r.risk_level === 'high' ? 'red' : r.risk_level === 'medium' ? 'amber' : 'green',
        riskLabel: RISK_LABEL[r.risk_level] || r.risk_level,
      }));

      let match = null;
      if (card.wardrobe_match) {
        const m = card.wardrobe_match;
        match = {
          status: m.status,
          matched: (m.matched_items || []).map((i) => Object.assign({}, i, { _url: api.resolveImageUrl(i.image_url), statusLabel: i.status === 'active' ? '常穿' : '闲置' })),
          clash: (m.clash_items || []).map((i) => Object.assign({}, i, { _url: api.resolveImageUrl(i.image_url), statusLabel: i.status === 'active' ? '常穿' : '闲置' })),
          tips: m.styling_tips || [],
        };
      }

      let pk = null;
      if (card.pk_comparison) {
        const p = card.pk_comparison;
        pk = {
          winner_candidate_id: p.winner_candidate_id,
          reason: p.reason,
          candidates: (p.candidates || []).map((c) => {
            const b = VERDICT_BADGE[c.verdict] || { label: c.verdict, tone: 'amber' };
            return {
              candidate_id: c.candidate_id,
              verdictLabel: b.label,
              tone: b.tone,
              priceText: fenToYuan(c.detected_price_fen),
              fit_comment: c.fit_comment,
              care_comment: c.care_comment,
              match_comment: c.match_comment,
            };
          }),
        };
      }

      this.setData({
        badge,
        oneLiner: card.one_liner || '',
        priceText: fenToYuan(card.detected_price_fen),
        risk: card.evidence_quality === 'low' ? '证据不足' :
          (RISK_LABEL[card.dust_risk] || (card.dust_prob == null ? '暂无法评估' :
            (card.dust_prob >= 70 ? '高' : (card.dust_prob >= 35 ? '中' : '低')))),
        radar,
        sizeAdvice,
        hasSize: !!(sizeAdvice && (sizeAdvice.recommended_size || sizeAdvice.comparison_note)),
        missing: card.missing_evidence || [],
        match,
        pk,
        pitfalls: card.suggested_pitfalls || [],
      });
    },
  },
});
