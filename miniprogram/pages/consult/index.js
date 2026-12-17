const api = require('../../utils/api');
const { yuanToFen, fenToYuan, VERDICT_BADGE, DECISION_STATUS_LABEL, MODE_LABEL } = require('../../utils/format');

const CATEGORIES = ['top', 'bottom', 'outer', 'dress', 'shoes_acc'];
const QUICK_TAGS = ['挂拍看值不值', '懒得打理怕吃灰', '尺码拿不准', '怕显胖显壮', '通勤穿', '价格虚高嫌疑', '想要基础百搭款', '怕撞款'];

const CONFIRM_TEXT = {
  confirm_rescue: '确认把这件衣服盘活为「常穿主力」？',
  declutter_item: '确认把这件衣服断舍离归档？',
  keep_arrival: '确认留下这件衣服？',
};

function tagViews(selected) {
  return QUICK_TAGS.map((t) => ({ text: t, on: (selected || []).indexOf(t) >= 0 }));
}

Page({
  data: {
    persona: 'spicy',
    mode: 'single',
    demoMode: false,
    sampleLoading: false,
    demoSamples: null,
    idleItems: [],
    single: { images: [], note: '', price: '', tags: tagViews([]) },
    pk: {
      slots: [
        { id: 'A', images: [], note: '', price: '' },
        { id: 'B', images: [], note: '', price: '' },
        { id: 'C', images: [], note: '', price: '' },
      ],
      note: '',
      tags: tagViews([]),
    },
    rescue: { itemId: null, itemName: '', itemUrl: '', images: [], note: '', tags: tagViews([]) },
    loading: { active: false, stage: '' },
    session: null,
    lastSession: null,
    sessionCandidates: [],
    sessionStatusLabel: '',
    messages: [],
    updated: false,
    followupText: '',
    followupImages: [],
    showHistory: false,
    history: [],
    popup: null,
    confirmText: '',
    confirmAction: '',
    bacaoCands: [],
    bacaoRef: 'A',
    bacaoAmount: '',
    bacaoTitle: '',
    bacaoPitfallOptions: [],
    buyChoices: [],
    categoryNames: ['上装', '下装', '外套', '连衣裙', '鞋履配饰'],
    returnReason: '',
    returnAmount: '',
    returnPitfallOptions: [],
  },

  onLoad() {
    this._sessionSeq = 0;
    this._draftRev = { single: 0, pk: 0, rescue: 0 };
    this.loadHistory();
    if (api.isDemo) this.loadDemoSamples();
    api.request({ path: '/api/profile' }).then(p => {
      if (!this._pickedPersona && !this.data.session) this.setData({ persona: p.default_persona || 'spicy' });
    }).catch(() => {});
    this.loadIdleWardrobe();
  },

  _nextSessionSeq() {
    this._sessionSeq = (this._sessionSeq || 0) + 1;
    return this._sessionSeq;
  },

  _bumpDraftRev(modeKey) {
    if (!this._draftRev) this._draftRev = { single: 0, pk: 0, rescue: 0 };
    this._draftRev[modeKey] = (this._draftRev[modeKey] || 0) + 1;
    return this._draftRev[modeKey];
  },

  _getDraftRev(modeKey) {
    if (!this._draftRev) this._draftRev = { single: 0, pk: 0, rescue: 0 };
    return this._draftRev[modeKey] || 0;
  },

  onShow() {
    const app = getApp();
    const intent = app.globalData.consultIntent;
    if (intent && intent.mode === 'rescue' && intent.item) {
      app.globalData.consultIntent = null;
      this._nextSessionSeq();
      this._bumpDraftRev('rescue');
      const updates = {
        mode: 'rescue',
        persona: 'gentle',
        'rescue.itemId': intent.item.id,
        'rescue.itemName': intent.item.name,
        'rescue.itemUrl': api.resolveImageUrl(intent.item.image_url),
        'rescue.images': [],
      };
      if (this.data.session) {
        updates.lastSession = { id: this.data.session.id, title: this.data.session.title };
        updates.session = null;
        updates.sessionCandidates = [];
        updates.messages = [];
        updates.updated = false;
      }
      this.setData(updates);
    }
    this.setData({ demoMode: !!app.globalData.demoMode });
    if (app.globalData.sessionsDirty) {
      app.globalData.sessionsDirty = false;
      this.loadHistory();
    }
    if (app.globalData.wardrobeDirty || this.data.mode === 'rescue') {
      app.globalData.wardrobeDirty = false;
      this.loadIdleWardrobe();
    }
  },

  loadDemoSamples() {
    api.request({ path: '/api/consult/demo-samples' }).then((res) => {
      this.setData({ demoSamples: res || null });
    }).catch(() => {});
  },

  loadIdleWardrobe() {
    api.request({ path: '/api/wardrobe?status=idle' }).then((list) => {
      const idleItems = (list || []).map((it) => ({
        id: it.id,
        name: it.name,
        color: it.color,
        priceText: fenToYuan(it.paid_price_fen),
        _url: api.resolveImageUrl(it.image_url),
      }));
      this.setData({ idleItems });
    }).catch(() => {});
  },

  switchPersona(e) {
    this._pickedPersona = true;
    this.setData({ persona: e.currentTarget.dataset.p });
  },

  // 修复：在查看鉴定结果页时点击顶部三个模式标题，立即使任何在途旧会话刷新请求失效并切回所选模式工作台
  switchMode(e) {
    const nextMode = e.currentTarget.dataset.m;
    this._nextSessionSeq();
    const updates = { mode: nextMode };
    if (this.data.session) {
      updates.lastSession = { id: this.data.session.id, title: this.data.session.title };
      updates.session = null;
      updates.sessionCandidates = [];
      updates.messages = [];
      updates.updated = false;
    }
    if (nextMode === 'rescue') {
      this.loadIdleWardrobe();
    }
    this.setData(updates);
  },

  restoreLastSession() {
    if (!this.data.lastSession) return;
    this.refreshSession(this.data.lastSession.id);
  },

  // ---- 一键装填真实买家样衣（带草稿版本号防晚到覆盖 + 全settled释放锁防并发重叠） ----
  fillSingleSample(e) {
    if (this.data.sampleLoading) return;
    const idx = Number(e.currentTarget.dataset.i || 0);
    const samples = (this.data.demoSamples && this.data.demoSamples.single_samples) || [];
    const sample = samples[idx];
    if (!sample) return;
    const expectedRev = this._bumpDraftRev('single');
    this.setData({ sampleLoading: true });
    wx.showLoading({ title: '装填样衣实拍图' });
    api.downloadTempFiles(sample.image_urls || [])
      .then((tempPaths) => {
        wx.hideLoading();
        if (this._getDraftRev('single') !== expectedRev) {
          this.setData({ sampleLoading: false });
          return;
        }
        this.setData({
          sampleLoading: false,
          persona: 'spicy',
          single: {
            images: tempPaths,
            note: sample.note || '',
            price: sample.price || '',
            tags: tagViews(sample.tags || []),
          },
        });
        wx.showToast({ title: '已装填样衣，点开始鉴款即可', icon: 'none' });
      })
      .catch((err) => {
        wx.hideLoading();
        this.setData({ sampleLoading: false });
        wx.showToast({ title: (err && err.message) || '样衣加载失败', icon: 'none' });
      });
  },

  fillPkSample() {
    if (this.data.sampleLoading) return;
    const pkSample = this.data.demoSamples && this.data.demoSamples.pk_sample;
    if (!pkSample || !pkSample.slots) return;
    const expectedRev = this._bumpDraftRev('pk');
    this.setData({ sampleLoading: true });
    wx.showLoading({ title: '装填3款实拍图' });
    const flatUrls = [];
    const slotSlices = pkSample.slots.map((slot) => {
      const start = flatUrls.length;
      (slot.image_urls || []).forEach((u) => flatUrls.push(u));
      return { slot, start, end: flatUrls.length };
    });
    api.downloadTempFiles(flatUrls)
      .then((flatPaths) => {
        wx.hideLoading();
        if (this._getDraftRev('pk') !== expectedRev) {
          this.setData({ sampleLoading: false });
          return;
        }
        const newSlots = slotSlices.map((s) => ({
          id: s.slot.id,
          images: flatPaths.slice(s.start, s.end),
          note: s.slot.note || '',
          price: s.slot.price || '',
        }));
        this.setData({
          sampleLoading: false,
          persona: 'spicy',
          pk: {
            slots: newSlots,
            note: pkSample.note || '',
            tags: tagViews(pkSample.tags || []),
          },
        });
        wx.showToast({ title: '已装填A/B/C三款，点开始PK即可', icon: 'none' });
      })
      .catch((err) => {
        wx.hideLoading();
        this.setData({ sampleLoading: false });
        wx.showToast({ title: (err && err.message) || '样衣加载失败', icon: 'none' });
      });
  },

  // ---- 单件 ----
  chooseSingleImage() {
    const left = 4 - this.data.single.images.length;
    if (left <= 0) return;
    wx.chooseMedia({
      count: left,
      mediaType: ['image'],
      success: (res) => {
        this._bumpDraftRev('single');
        const paths = res.tempFiles.map((f) => f.tempFilePath);
        this.setData({ 'single.images': this.data.single.images.concat(paths) });
      },
    });
  },
  removeSingleImage(e) {
    this._bumpDraftRev('single');
    const i = e.currentTarget.dataset.i;
    const images = this.data.single.images.slice();
    images.splice(i, 1);
    this.setData({ 'single.images': images });
  },
  onSingleNote(e) {
    this._bumpDraftRev('single');
    this.setData({ 'single.note': e.detail.value });
  },
  onSinglePrice(e) {
    this._bumpDraftRev('single');
    this.setData({ 'single.price': e.detail.value });
  },
  toggleSingleTag(e) {
    this._bumpDraftRev('single');
    const i = e.currentTarget.dataset.i;
    this.setData({ ['single.tags[' + i + '].on']: !this.data.single.tags[i].on });
  },

  // ---- PK ----
  autoSplit() {
    wx.chooseMedia({
      count: 3,
      mediaType: ['image'],
      success: (res) => {
        this._bumpDraftRev('pk');
        const paths = res.tempFiles.map((f) => f.tempFilePath);
        const slots = this.data.pk.slots.map((s) => Object.assign({}, s));
        paths.forEach((p, i) => {
          if (slots[i]) {
            const existing = slots[i].images || [];
            slots[i].images = existing.length ? existing.concat([p]).slice(0, 3) : [p];
          }
        });
        this.setData({ 'pk.slots': slots });
      },
    });
  },
  chooseSlotImage(e) {
    const i = e.currentTarget.dataset.i;
    const slot = this.data.pk.slots[i];
    const left = 3 - slot.images.length;
    if (left <= 0) return;
    wx.chooseMedia({
      count: left,
      mediaType: ['image'],
      success: (res) => {
        this._bumpDraftRev('pk');
        const paths = res.tempFiles.map((f) => f.tempFilePath);
        this.setData({ ['pk.slots[' + i + '].images']: slot.images.concat(paths) });
      },
    });
  },
  removeSlotImage(e) {
    this._bumpDraftRev('pk');
    const i = e.currentTarget.dataset.i;
    const j = e.currentTarget.dataset.j;
    const images = this.data.pk.slots[i].images.slice();
    images.splice(j, 1);
    this.setData({ ['pk.slots[' + i + '].images']: images });
  },
  onSlotNote(e) {
    this._bumpDraftRev('pk');
    const i = e.currentTarget.dataset.i;
    this.setData({ ['pk.slots[' + i + '].note']: e.detail.value });
  },
  onSlotPrice(e) {
    this._bumpDraftRev('pk');
    const i = e.currentTarget.dataset.i;
    this.setData({ ['pk.slots[' + i + '].price']: e.detail.value });
  },
  onPkNote(e) {
    this._bumpDraftRev('pk');
    this.setData({ 'pk.note': e.detail.value });
  },
  togglePkTag(e) {
    this._bumpDraftRev('pk');
    const i = e.currentTarget.dataset.i;
    this.setData({ ['pk.tags[' + i + '].on']: !this.data.pk.tags[i].on });
  },

  // ---- 盘活 ----
  pickIdleItem(e) {
    const id = Number(e.currentTarget.dataset.id);
    const found = this.data.idleItems.find((it) => it.id === id);
    if (!found) return;
    this.setData({
      persona: 'gentle',
      'rescue.itemId': found.id,
      'rescue.itemName': found.name,
      'rescue.itemUrl': found._url,
      'rescue.images': [],
    });
  },
  chooseRescueImage() {
    wx.chooseMedia({
      count: 1,
      mediaType: ['image'],
      success: (res) => {
        this.setData({ 'rescue.images': [res.tempFiles[0].tempFilePath], 'rescue.itemId': null, 'rescue.itemName': '', 'rescue.itemUrl': '' });
      },
    });
  },
  clearRescueItem() {
    this.setData({ 'rescue.itemId': null, 'rescue.itemName': '', 'rescue.itemUrl': '', 'rescue.images': [] });
  },
  onRescueNote(e) { this.setData({ 'rescue.note': e.detail.value }); },
  toggleRescueTag(e) {
    const i = e.currentTarget.dataset.i;
    this.setData({ ['rescue.tags[' + i + '].on']: !this.data.rescue.tags[i].on });
  },

  // ---- 鉴定 ----
  preparePlan() {
    const mode = this.data.mode;
    const plan = { paths: [], candidates: [], wardrobe_item_id: null, quick_tags: [], note: '' };
    if (mode === 'single') {
      const d = this.data.single;
      if (!d.images.length) return { error: '请先上传至少 1 张商品图' };
      plan.paths = d.images;
      plan.candidates = [{ candidate_id: 'A', note: d.note, price_fen: yuanToFen(d.price), imageIds: d.images.map((_, j) => j) }];
      plan.quick_tags = d.tags.filter((t) => t.on).map((t) => t.text);
      plan.note = d.note;
    } else if (mode === 'pk') {
      const slots = this.data.pk.slots;
      let base = 0;
      slots.forEach((slot) => {
        if (slot.images.length) {
          const ids = [];
          slot.images.forEach(() => ids.push(base++));
          plan.paths = plan.paths.concat(slot.images);
          plan.candidates.push({ candidate_id: slot.id, note: slot.note, price_fen: yuanToFen(slot.price), imageIds: ids });
        }
      });
      if (plan.candidates.length < 2) return { error: 'PK 至少需要 2 款图片' };
      plan.quick_tags = this.data.pk.tags.filter((t) => t.on).map((t) => t.text);
      plan.note = this.data.pk.note;
    } else {
      const d = this.data.rescue;
      if (d.itemId) {
        plan.wardrobe_item_id = d.itemId;
      } else if (d.images.length) {
        plan.paths = d.images;
        plan.candidates = [{ candidate_id: 'A', note: d.note || '待盘活单品', price_fen: null, imageIds: [0] }];
      } else {
        return { error: '请点选上方衣橱吃灰单品，或上传 1 张待盘活衣服图' };
      }
      plan.quick_tags = d.tags.filter((t) => t.on).map((t) => t.text);
      plan.note = d.note;
    }
    return plan;
  },

  async startAnalyze() {
    if (this.data.loading.active) return;
    const plan = this.preparePlan();
    if (plan.error) return wx.showToast({ title: plan.error, icon: 'none' });
    const analyzeSeq = this._nextSessionSeq();
    const { mode, persona } = this.data;
    const draft = Object.assign({ mode, persona }, plan);
    this.setData({ loading: { active: true, stage: '正在核对商品图片和你的需求…' } });
    try {
      const session = await api.analyzeDraft(this, '/api/consult/analyze', draft, ids => ({
        mode, persona, wardrobe_item_id: plan.wardrobe_item_id, quick_tags: plan.quick_tags, note: plan.note,
        candidates: plan.candidates.map(c => ({
          candidate_id: c.candidate_id, note: c.note, price_fen: c.price_fen,
          image_ids: c.imageIds.map(i => ids[i]),
        })),
      }));
      if (this._sessionSeq !== analyzeSeq) return;
      this.setData({ lastSession: null, updated: false, followupText: '', followupImages: [] });
      this.applySessionView(session);
      this.refreshSession(session.id);
      this.loadHistory();
    } catch (err) {
      if (err.statusCode === 0 && this._pending) {
        this.lastRequestId = this._pending.id;
        wx.showModal({
          title: '连接中断', content: '请求可能仍在处理中，尝试找回结果？',
          success: r => { if (r.confirm) this.recover(); },
        });
      } else wx.showToast({ title: err.message || '鉴定失败', icon: 'none' });
    } finally {
      this.setData({ loading: { active: false, stage: '' } });
    }
  },

  async recover(attempt) {
    if (!this.lastRequestId) return;
    const step = typeof attempt === 'number' ? attempt : 0;
    const seq = step === 0 ? this._nextSessionSeq() : this._sessionSeq;
    try {
      const session = await api.fetchByRequest(this.lastRequestId);
      if (this._sessionSeq !== seq) return;
      this._pending = null;
      this.setData({ updated: false, followupText: '', followupImages: [] });
      this.applySessionView(session);
      this.refreshSession(session.id);
      this.loadHistory();
    } catch (err) {
      if (this._sessionSeq !== seq) return;
      if ((err.statusCode === 404 || err.statusCode === 0) && step < 2) {
        setTimeout(() => this.recover(step + 1), 1500 * (step + 1));
        return;
      }
      wx.showToast({ title: err.message || '找回失败', icon: 'none' });
    }
  },

  applySessionView(s) {
    const cands = (s.candidate_cards || []).map((c) => {
      const urls = (c.image_urls || []).map(api.resolveImageUrl).filter(Boolean);
      return {
        candidate_id: c.candidate_id,
        coverUrl: urls[0] || api.resolveImageUrl(s.cover_image_url),
        allUrls: urls,
        note: c.note || '',
        priceText: c.price_fen ? fenToYuan(c.price_fen) : '',
      };
    });
    const updates = {
      session: s,
      sessionCandidates: cands,
      sessionStatusLabel: DECISION_STATUS_LABEL[s.decision_status] || s.decision_status,
    };
    if (s.mode === 'single' || s.mode === 'pk' || s.mode === 'rescue') {
      updates.mode = s.mode;
    }
    this.setData(updates);
  },

  previewSessionImage(e) {
    const url = e.currentTarget.dataset.url;
    if (!url) return;
    const all = [];
    (this.data.sessionCandidates || []).forEach((c) => {
      (c.allUrls || []).forEach((u) => {
        if (all.indexOf(u) < 0) all.push(u);
      });
    });
    wx.previewImage({ current: url, urls: all.length ? all : [url] });
  },

  refreshSession(id) {
    const seq = this._nextSessionSeq();
    api.request({ path: '/api/consult/' + id }).then((s) => {
      if (this._sessionSeq !== seq) return;
      this.applySessionView(s);
      const messages = (s.messages || []).map((m) => ({
        id: m.id,
        role: m.role,
        content: m.content,
        _urls: (m.image_urls || []).map(api.resolveImageUrl).filter(Boolean),
        verdict_revision_after: m.verdict_revision_after,
      }));
      this.setData({ messages });
    }).catch(() => {});
  },

  backToDraft() {
    this._nextSessionSeq();
    const last = this.data.session ? { id: this.data.session.id, title: this.data.session.title } : null;
    const nextMode = (this.data.session && ['single', 'pk', 'rescue'].indexOf(this.data.session.mode) >= 0)
      ? this.data.session.mode
      : (this.data.mode || 'single');
    this.setData({ mode: nextMode, session: null, sessionCandidates: [], messages: [], updated: false, lastSession: last });
  },

  // ---- 追问 ----
  chooseFollowupImage() {
    const left = 3 - this.data.followupImages.length;
    if (left <= 0) return;
    wx.chooseMedia({
      count: left,
      mediaType: ['image'],
      success: (res) => {
        const paths = res.tempFiles.map((f) => f.tempFilePath);
        this.setData({ followupImages: this.data.followupImages.concat(paths) });
      },
    });
  },
  removeFollowupImage(e) {
    const i = e.currentTarget.dataset.i;
    const images = this.data.followupImages.slice();
    images.splice(i, 1);
    this.setData({ followupImages: images });
  },
  onFollowupText(e) { this.setData({ followupText: e.detail.value }); },
  async sendFollowup() {
    const content = this.data.followupText.trim();
    const images = this.data.followupImages;
    if (this.data.sending || (!content && !images.length)) return;
    this.setData({ sending: true });
    const session = this.data.session;
    const seq = this._sessionSeq;
    try {
      let uploadErr = null;
      const files = await api.uploadImages(images, (err) => {
        if (!uploadErr) uploadErr = err;
      });
      if (files.some(f => !f)) throw uploadErr || { message: '补充图片上传失败，请重试' };
      const res = await api.request({
        path: '/api/consult/' + session.id + '/followup', method: 'POST', timeout: 60000,
        data: { expected_version: session.version, content, image_ids: files.map(f => f.image_id) },
      });
      if (this._sessionSeq === seq && this.data.session && this.data.session.id === session.id) {
        this.setData({ followupText: '', followupImages: [], updated: !!res.updated_verdict_card });
        this.refreshSession(session.id);
      }
    } catch (err) {
      wx.showToast({ title: err.message || '追问失败', icon: 'none' });
    } finally { this.setData({ sending: false }); }
  },

  feedback(e) {
    const id = this.data.session.id;
    const helpful = e.currentTarget.dataset.vote === 'yes';
    api.request({ path: '/api/consult/' + id + '/feedback', method: 'PUT', data: { helpful } })
      .then(() => {
        if (this.data.session && this.data.session.id === id) this.setData({ 'session.helpful': helpful });
      }).catch(err => wx.showToast({ title: err.message, icon: 'none' }));
  },

  // ---- 历史与实战案例 ----
  openHistory() {
    this.setData({ showHistory: true });
    this.loadHistory();
  },
  closeHistory() { this.setData({ showHistory: false }); },
  loadHistory() {
    api.request({ path: '/api/consult' }).then((list) => {
      this.setData({
        history: (list || []).map((s) => {
          const vc = s.verdict_card || {};
          const vb = VERDICT_BADGE[vc.verdict] || { label: '诊断报告', tone: 'amber' };
          return {
            id: s.id,
            title: s.title,
            coverUrl: api.resolveImageUrl(s.cover_image_url),
            oneLiner: vc.one_liner || '',
            verdictLabel: vb.label,
            verdictTone: vb.tone,
            modeLabel: MODE_LABEL[s.mode] || s.mode,
            statusLabel: DECISION_STATUS_LABEL[s.decision_status] || s.decision_status,
            isPending: s.decision_status === 'pending',
            created_at: (s.created_at || '').slice(0, 16).replace('T', ' '),
          };
        }),
      });
    }).catch(() => {});
  },
  openHistoryItem(e) {
    const id = e.currentTarget.dataset.id;
    this.setData({ showHistory: false, updated: false });
    this.refreshSession(id);
  },

  // ---- 决策 ----
  decide(e) {
    const action = e.currentTarget.dataset.a;
    const card = this.data.session.verdict_card || {};
    if (action === 'bacao') {
      const cands = card.pk_comparison ? card.pk_comparison.candidates.map((c) => c.candidate_id) : ['A'];
      const ref = cands[0] || 'A';
      const refPrice = card.pk_comparison
        ? ((card.pk_comparison.candidates.find((c) => c.candidate_id === ref) || {}).detected_price_fen)
        : card.detected_price_fen;
      this.setData({
        popup: { type: 'bacao', action: 'bacao' },
        bacaoCands: cands,
        bacaoRef: ref,
        bacaoAmount: refPrice === null || refPrice === undefined ? '' : String(refPrice / 100),
        bacaoTitle: this.data.session.title || '',
        bacaoPitfallOptions: (card.suggested_pitfalls || []).map((t) => ({ text: t, on: false })),
      });
    } else if (action === 'buy') {
      let choices;
      if (this.data.session.mode === 'pk' && card.pk_comparison) {
        const winId = card.pk_comparison.winner_candidate_id;
        choices = card.pk_comparison.candidates.map((c) => ({
          candidate_id: c.candidate_id,
          selected: winId ? c.candidate_id === winId : false,
          status: 'pending_verify',
          price: c.detected_price_fen === null || c.detected_price_fen === undefined ? '' : String(c.detected_price_fen / 100),
          deadline: '',
        }));
      } else {
        choices = [{
          candidate_id: 'A',
          selected: true,
          status: 'pending_verify',
          price: card.detected_price_fen === null || card.detected_price_fen === undefined ? '' : String(card.detected_price_fen / 100),
          deadline: '',
        }];
      }
      choices.forEach(c => {
        const product = this.data.session.candidate_cards.find(p => p.candidate_id === c.candidate_id);
        c.categoryIndex = CATEGORIES.indexOf(product && product.category);
        if (product && product.price_fen != null) c.price = String(product.price_fen / 100);
      });
      this.setData({ popup: { type: 'buy', action: 'buy' }, buyChoices: choices });
    } else if (action === 'return_arrival') {
      this.setData({
        popup: { type: 'return_arrival', action: 'return_arrival' }, returnReason: '',
        returnAmount: card.detected_price_fen === null || card.detected_price_fen === undefined ? '' : String(card.detected_price_fen / 100),
        returnPitfallOptions: (card.suggested_pitfalls || []).map((t) => ({ text: t, on: false })),
      });
    } else {
      this.setData({ popup: { type: 'confirm', action }, confirmText: CONFIRM_TEXT[action] || '确认执行？' });
    }
  },

  closePopup() { this.setData({ popup: null }); },
  setBacaoRef(e) {
    const ref = e.currentTarget.dataset.c;
    const card = (this.data.session && this.data.session.verdict_card) || {};
    const updates = { bacaoRef: ref };
    if (card.pk_comparison) {
      const found = (card.pk_comparison.candidates || []).find((c) => c.candidate_id === ref);
      if (found && found.detected_price_fen !== null && found.detected_price_fen !== undefined) {
        updates.bacaoAmount = String(found.detected_price_fen / 100);
      }
    }
    this.setData(updates);
  },
  onBacaoAmount(e) { this.setData({ bacaoAmount: e.detail.value }); },
  onBacaoTitle(e) { this.setData({ bacaoTitle: e.detail.value }); },
  toggleBacaoPitfall(e) {
    const i = e.currentTarget.dataset.i;
    this.setData({ ['bacaoPitfallOptions[' + i + '].on']: !this.data.bacaoPitfallOptions[i].on });
  },

  toggleBuyChoice(e) {
    const i = e.currentTarget.dataset.i;
    this.setData({ ['buyChoices[' + i + '].selected']: !this.data.buyChoices[i].selected });
  },
  setBuyStatus(e) {
    const i = e.currentTarget.dataset.i;
    const st = e.currentTarget.dataset.s;
    this.setData({ ['buyChoices[' + i + '].status']: st });
  },
  onBuyPrice(e) {
    const i = e.currentTarget.dataset.i;
    this.setData({ ['buyChoices[' + i + '].price']: e.detail.value });
  },
  onBuyCategory(e) {
    this.setData({ ['buyChoices[' + e.currentTarget.dataset.i + '].categoryIndex']: Number(e.detail.value) });
  },
  onReturnReason(e) { this.setData({ returnReason: e.detail.value }); },
  onBuyDeadline(e) {
    const i = e.currentTarget.dataset.i;
    this.setData({ ['buyChoices[' + i + '].deadline']: e.detail.value });
  },

  onReturnAmount(e) { this.setData({ returnAmount: e.detail.value }); },
  toggleReturnPitfall(e) {
    const i = e.currentTarget.dataset.i;
    this.setData({ ['returnPitfallOptions[' + i + '].on']: !this.data.returnPitfallOptions[i].on });
  },

  submitDecision(payload) {
    return api.request({
      path: '/api/consult/' + this.data.session.id + '/decision',
      method: 'POST',
      data: payload,
      header: { 'Idempotency-Key': api.newIdempotencyKey() },
      timeout: 60000,
    });
  },

  afterDecision() {
    this.setData({ popup: null });
    const app = getApp();
    app.globalData.wardrobeDirty = true;
    app.globalData.profileDirty = true;
    app.globalData.sessionsDirty = true;
    wx.showToast({ title: '已完成', icon: 'success' });
    this.refreshSession(this.data.session.id);
    this.loadHistory();
    this.loadIdleWardrobe();
  },

  submitBacao() {
    if (this._deciding) return;
    this._deciding = true;
    const amount = yuanToFen(this.data.bacaoAmount);
    const payload = {
      action: 'bacao',
      expected_version: this.data.session.version,
      reference_candidate_id: this.data.bacaoRef,
      amount_fen: amount,
      item_title: this.data.bacaoTitle,
      confirmed_pitfalls: this.data.bacaoPitfallOptions.filter((p) => p.on).map((p) => p.text),
    };
    this.submitDecision(payload)
      .then(() => this.afterDecision())
      .catch((err) => wx.showToast({ title: err.message || '操作失败', icon: 'none' }))
      .finally(() => { this._deciding = false; });
  },

  submitBuy() {
    if (this._deciding) return;
    const choices = this.data.buyChoices
      .filter((c) => c.selected)
      .map((c) => ({
        candidate_id: c.candidate_id,
        status: c.status,
        category: CATEGORIES[c.categoryIndex],
        paid_price_fen: yuanToFen(c.price),
        return_deadline: c.status === 'pending_verify' && c.deadline ? c.deadline : null,
      }));
    if (!choices.length) {
      wx.showToast({ title: '请至少选择一款', icon: 'none' });
      return;
    }
    if (choices.some(c => !c.category)) return wx.showToast({ title: '请先确认商品品类', icon: 'none' });
    this._deciding = true;
    const payload = { action: 'buy', expected_version: this.data.session.version, choices };
    Promise.resolve(this.submitDecision(payload))
      .then(() => this.afterDecision())
      .catch((err) => wx.showToast({ title: err.message || '入库失败', icon: 'none' }))
      .finally(() => { this._deciding = false; });
  },

  submitReturn() {
    const amount = yuanToFen(this.data.returnAmount);
    const payload = {
      action: 'return_arrival',
      expected_version: this.data.session.version,
      reason: this.data.returnReason.trim(),
      amount_fen: amount,
      confirmed_pitfalls: this.data.returnPitfallOptions.filter(p => p.on).map(p => p.text)
        .concat(this.data.returnReason.trim()).filter(Boolean),
    };
    this.confirmWithItem(payload);
  },

  confirmWithItem(payload) {
    if (this._deciding) return;
    const itemId = this.data.session.target_item_id;
    if (!itemId) {
      wx.showToast({ title: '该会话未关联衣橱单品', icon: 'none' });
      return;
    }
    this._deciding = true;
    api.request({ path: '/api/wardrobe/' + itemId })
      .then((item) => this.submitDecision(Object.assign({ expected_item_version: item.version }, payload)))
      .then(() => this.afterDecision())
      .catch((err) => wx.showToast({ title: err.message || '操作失败', icon: 'none' }))
      .finally(() => { this._deciding = false; });
  },

  submitConfirm() {
    const action = this.data.popup.action;
    const payload = { action, expected_version: this.data.session.version };
    this.confirmWithItem(payload);
  },
});
