const api = require('../../utils/api');
const { fenToYuan, yuanToFen } = require('../../utils/format');

const BODY_TRAITS = ['肩宽', '胯宽', '大腿粗', '小腿粗', '腰长', '脖子短', '手臂粗', '溜肩', '小个子', '高个子'];
const LIFESTYLE = ['通勤', '久坐', '健身', '常出差', '怕冷', '怕热', '懒打理', '常逛街'];
const VALUE_LABEL = { shoulder: '肩宽', bust: '胸围', length: '衣长', sleeve: '袖长', waist: '腰围', hip: '臀围' };

function optionViews(list, selected) {
  return list.map((t) => ({ text: t, on: (selected || []).indexOf(t) >= 0 }));
}

function numStr(v) {
  return v === null || v === undefined ? '' : String(v);
}
function toNumOrNull(s) {
  if (s === '' || s === null || s === undefined) return null;
  const n = Number(s);
  return Number.isFinite(n) ? n : null;
}

Page({
  data: {
    demoMode: false,
    height: '',
    weight: '',
    skinTone: '',
    defaultPersona: 'spicy',
    bodyTraitOptions: optionViews(BODY_TRAITS, []),
    lifestyleOptions: optionViews(LIFESTYLE, []),
    topBenchmark: { shoulder: '', bust: '', length: '', sleeve: '', note: '' },
    bottomBenchmark: { waist: '', hip: '', length: '', note: '' },
    savings: null,
    savingsRows: [],
    showSavingsDetail: false,
    manualSaving: { show: false, item_title: '', amount: '', record_type: 'bacao', reason: '' },
    rules: [],
    newRuleText: '',
    sizeChartPreview: null,
    feedbackModal: { show: false, category: 'suggestion', content: '', contact: '' },
  },

  onLoad() {
    this.setData({ demoMode: !!getApp().globalData.demoMode });
    this.loadProfile();
    this.loadSavings();
    this.loadRules();
  },

  onShow() {
    const app = getApp();
    this.setData({ demoMode: !!app.globalData.demoMode });
    if (app.globalData.profileDirty) {
      app.globalData.profileDirty = false;
      this.loadSavings();
      this.loadRules();
    }
  },

  loadProfile() {
    api.request({ path: '/api/profile' }).then((p) => {
      const top = p.top_benchmark || {};
      const bottom = p.bottom_benchmark || {};
      this.setData({
        height: numStr(p.height_cm),
        weight: numStr(p.weight_kg),
        skinTone: p.skin_tone || '',
        defaultPersona: p.default_persona || 'spicy',
        bodyTraitOptions: optionViews(BODY_TRAITS, p.body_traits || []),
        lifestyleOptions: optionViews(LIFESTYLE, p.lifestyle_prefs || []),
        topBenchmark: { shoulder: numStr(top.shoulder), bust: numStr(top.bust), length: numStr(top.length), sleeve: numStr(top.sleeve), note: top.note || '' },
        bottomBenchmark: { waist: numStr(bottom.waist), hip: numStr(bottom.hip), length: numStr(bottom.length), note: bottom.note || '' },
      });
    }).catch(() => {});
  },

  onHeight(e) { this.setData({ height: e.detail.value }); },
  onWeight(e) { this.setData({ weight: e.detail.value }); },
  onSkinTone(e) { this.setData({ skinTone: e.detail.value }); },
  setPersona(e) { this.setData({ defaultPersona: e.currentTarget.dataset.p }); },
  toggleBodyTrait(e) {
    const i = e.currentTarget.dataset.i;
    this.setData({ ['bodyTraitOptions[' + i + '].on']: !this.data.bodyTraitOptions[i].on });
  },
  toggleLifestyle(e) {
    const i = e.currentTarget.dataset.i;
    this.setData({ ['lifestyleOptions[' + i + '].on']: !this.data.lifestyleOptions[i].on });
  },
  onTopBench(e) {
    const k = e.currentTarget.dataset.k;
    this.setData({ ['topBenchmark.' + k]: e.detail.value });
  },
  onBottomBench(e) {
    const k = e.currentTarget.dataset.k;
    this.setData({ ['bottomBenchmark.' + k]: e.detail.value });
  },

  saveProfile() {
    if (this._savingProfile) return;
    this._savingProfile = true;
    const t = this.data.topBenchmark;
    const b = this.data.bottomBenchmark;
    const payload = {
      height_cm: toNumOrNull(this.data.height),
      weight_kg: toNumOrNull(this.data.weight),
      skin_tone: this.data.skinTone || null,
      body_traits: this.data.bodyTraitOptions.filter((x) => x.on).map((x) => x.text),
      lifestyle_prefs: this.data.lifestyleOptions.filter((x) => x.on).map((x) => x.text),
      top_benchmark: { shoulder: toNumOrNull(t.shoulder), bust: toNumOrNull(t.bust), length: toNumOrNull(t.length), sleeve: toNumOrNull(t.sleeve), note: t.note || null },
      bottom_benchmark: { waist: toNumOrNull(b.waist), hip: toNumOrNull(b.hip), length: toNumOrNull(b.length), note: b.note || null },
      default_persona: this.data.defaultPersona,
    };
    api.request({ path: '/api/profile', method: 'PUT', data: payload })
      .then(() => { wx.showToast({ title: '已保存', icon: 'success' }); })
      .catch((err) => wx.showToast({ title: err.message || '保存失败', icon: 'none' }))
      .finally(() => { this._savingProfile = false; });
  },

  // ---- 省钱账本 ----
  loadSavings() {
    api.request({ path: '/api/profile/savings' }).then((s) => {
      const rows = (s.records || []).map((r) => ({
        id: r.id,
        item_title: r.item_title,
        amountText: fenToYuan(r.amount_fen),
        record_type: r.record_type,
        typeLabel: r.record_type === 'bacao' ? '买前拔草' : '退货止损',
        reason: r.reason,
        voided: !!r.voided_at,
        created_at: (r.created_at || '').slice(0, 10),
      }));
      this.setData({
        savings: {
          totalText: fenToYuan(s.total_fen),
          bacaoText: fenToYuan(s.bacao_amount_fen),
          returnText: fenToYuan(s.return_amount_fen),
          bacao_count: s.bacao_count,
          return_count: s.return_count,
        },
        savingsRows: rows,
      });
    }).catch(() => {});
  },

  toggleSavingsDetail() { this.setData({ showSavingsDetail: !this.data.showSavingsDetail }); },
  openManualSaving() {
    this.setData({ manualSaving: { show: true, item_title: '', amount: '', record_type: 'bacao', reason: '' } });
  },
  closeManualSaving() { this.setData({ 'manualSaving.show': false }); },
  onManualTitle(e) { this.setData({ 'manualSaving.item_title': e.detail.value }); },
  onManualAmount(e) { this.setData({ 'manualSaving.amount': e.detail.value }); },
  onManualReason(e) { this.setData({ 'manualSaving.reason': e.detail.value }); },
  setManualType(e) { this.setData({ 'manualSaving.record_type': e.currentTarget.dataset.t }); },
  submitManualSaving() {
    const m = this.data.manualSaving;
    if (!m.item_title.trim()) {
      wx.showToast({ title: '请填写商品名称', icon: 'none' });
      return;
    }
    api.request({
      path: '/api/profile/savings',
      method: 'POST',
      data: { item_title: m.item_title, amount_fen: yuanToFen(m.amount), reason: m.reason, record_type: m.record_type },
    }).then(() => {
      this.setData({ 'manualSaving.show': false });
      this.loadSavings();
    }).catch((err) => wx.showToast({ title: err.message || '保存失败', icon: 'none' }));
  },
  voidSaving(e) {
    const id = e.currentTarget.dataset.id;
    api.request({ path: '/api/profile/savings/' + id + '/void', method: 'POST', data: {} }).then(() => {
      this.loadSavings();
    }).catch((err) => wx.showToast({ title: err.message || '操作失败', icon: 'none' }));
  },

  // ---- 避雷本 ----
  loadRules() {
    api.request({ path: '/api/profile/pitfall-rules' }).then((list) => {
      this.setData({ rules: list || [] });
    }).catch(() => {});
  },
  onNewRule(e) { this.setData({ newRuleText: e.detail.value }); },
  addRule() {
    const text = this.data.newRuleText.trim();
    if (!text) return;
    api.request({ path: '/api/profile/pitfall-rules', method: 'POST', data: { rule_text: text } }).then(() => {
      this.setData({ newRuleText: '' });
      this.loadRules();
    }).catch((err) => wx.showToast({ title: err.message || '添加失败', icon: 'none' }));
  },
  toggleRule(e) {
    const id = e.currentTarget.dataset.id;
    const is_active = !!e.detail.value;
    api.request({ path: '/api/profile/pitfall-rules/' + id, method: 'PUT', data: { is_active } }).then(() => {
      this.loadRules();
    }).catch((err) => wx.showToast({ title: err.message || '操作失败', icon: 'none' }));
  },
  deleteRule(e) {
    const id = e.currentTarget.dataset.id;
    api.request({ path: '/api/profile/pitfall-rules/' + id, method: 'DELETE' }).then(() => {
      this.loadRules();
    }).catch((err) => wx.showToast({ title: err.message || '删除失败', icon: 'none' }));
  },

  leave(e) {
    if (this._leaving) return;
    const erase = e.currentTarget.dataset.action === 'delete';
    wx.showModal({
      title: erase ? '注销并清除内测数据？' : '退出登录？',
      content: erase ? '将清除账号、图片、衣橱、分析和账本，保留匿名模型用量。已有加密备份会按保留期轮换清除。' : '下次进入需要重新输入邀请码。',
      confirmText: erase ? '确认注销' : '退出',
      success: (answer) => {
        if (!answer.confirm || this._leaving) return;
        this._leaving = true;
        api.request({ path: erase ? '/api/account/me' : '/api/account/logout', method: erase ? 'DELETE' : 'POST' })
          .then((res) => {
            api.reset();
            if (res.pending_files) wx.showModal({title: '账号已注销', content: '少量文件等待清理，请联系内测组织者。', showCancel: false});
          }).catch(err => wx.showToast({ title: err.message || '操作失败', icon: 'none' }))
          .finally(() => { this._leaving = false; });
      },
    });
  },

  // ---- 尺码表截图提取 ----
  chooseSizeChart(e) {
    const target = e.currentTarget.dataset.t;
    wx.chooseMedia({
      count: 1,
      mediaType: ['image'],
      success: (res) => {
        const filePath = res.tempFiles[0].tempFilePath;
        wx.showLoading({ title: '提取尺码' });
        api.uploadChart(filePath, target).then((payload) => {
          payload.valueRows = Object.keys(payload.values || {}).map((k) => ({
            key: k, label: target === 'bottom' && k === 'length' ? '裤长 / 裙长' : VALUE_LABEL[k] || k,
            val: payload.values[k] == null ? '未识别' : String(payload.values[k]),
          }));
          payload.canApply = payload.valueRows.some(row => row.val !== '未识别');
          this.setData({ sizeChartPreview: payload });
          wx.hideLoading();
        }).catch((err) => {
          wx.hideLoading();
          wx.showToast({ title: err.message || '提取失败', icon: 'none' });
        });
      },
    });
  },
  closeSizeChart() { this.setData({ sizeChartPreview: null }); },
  confirmSizeChart() {
    const p = this.data.sizeChartPreview;
    if (!p || !p.canApply) return;
    const target = p.target_type === 'bottom' ? 'bottomBenchmark' : 'topBenchmark';
    const merged = Object.assign({}, this.data[target]);
    Object.keys(p.values || {}).forEach((k) => {
      const v = p.values[k];
      if (v !== null && v !== undefined) merged[k] = String(v);
    });
    this.setData({ [target]: merged, sizeChartPreview: null });
    this.saveProfile();
  },

  exportPersonalData() {
    wx.showLoading({ title: '导出中' });
    api.request({ path: '/api/account/export' }).then((payload) => {
      wx.hideLoading();
      const text = JSON.stringify(payload, null, 2);
      wx.setClipboardData({
        data: text.slice(0, 60000),
        success: () => wx.showModal({
          title: '个人数据已导出',
          content: '已复制 JSON 摘要到剪贴板，共 ' + (payload.wardrobe_items || []).length + ' 件衣物、' + (payload.consult_sessions || []).length + ' 次鉴款记录。',
          showCancel: false,
        }),
      });
    }).catch((err) => {
      wx.hideLoading();
      wx.showToast({ title: err.message || '导出失败', icon: 'none' });
    });
  },
  openFeedbackModal() {
    this.setData({ feedbackModal: { show: true, category: 'suggestion', content: '', contact: '' } });
  },
  closeFeedbackModal() {
    this.setData({ 'feedbackModal.show': false });
  },
  setFeedbackCategory(e) {
    this.setData({ 'feedbackModal.category': e.currentTarget.dataset.c || 'suggestion' });
  },
  onFeedbackContent(e) {
    this.setData({ 'feedbackModal.content': e.detail.value });
  },
  onFeedbackContact(e) {
    this.setData({ 'feedbackModal.contact': e.detail.value });
  },
  submitAppFeedback() {
    const f = this.data.feedbackModal;
    if (!String(f.content || '').trim()) {
      return wx.showToast({ title: '请先填写反馈内容', icon: 'none' });
    }
    api.request({
      path: '/api/account/feedback',
      method: 'POST',
      data: { category: f.category, content: f.content.trim(), contact: (f.contact || '').trim() },
    }).then(() => {
      this.setData({ 'feedbackModal.show': false });
      wx.showToast({ title: '感谢反馈，已记录', icon: 'success' });
    }).catch((err) => wx.showToast({ title: err.message || '提交失败', icon: 'none' }));
  },
});
