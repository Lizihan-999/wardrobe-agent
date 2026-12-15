const api = require('../../utils/api');
const { fenToYuan, yuanToFen, STATUS_LABEL, CATEGORY_LABEL } = require('../../utils/format');

const CATEGORIES = ['top', 'bottom', 'outer', 'dress', 'shoes_acc'];
const SEASONS = ['春', '夏', '秋', '冬'];

function seasonViews(selected) {
  return SEASONS.map((s) => ({ text: s, on: (selected || []).indexOf(s) >= 0 }));
}

function defaultDeadline(days) {
  const d = new Date(Date.now() + (days || 7) * 86400000);
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return d.getFullYear() + '-' + m + '-' + day;
}

function daysLeft(deadline) {
  if (!deadline) return null;
  const end = new Date(deadline + 'T23:59:59');
  const now = new Date();
  return Math.max(0, Math.ceil((end - now) / 86400000));
}

Page({
  data: {
    statusFilter: 'all',
    categoryFilter: 'all',
    statusOptions: [
      { value: 'all', label: '日常在库' },
      { value: 'active', label: '🔥 常穿主力' },
      { value: 'idle', label: '🕸️ 吃灰闲置' },
      { value: 'pending_verify', label: '📦 待收货核验' },
      { value: 'returned_archived', label: '已退货与归档' },
    ],
    counts: { daily: 0, active: 0, idle: 0, pending_verify: 0, returned_archived: 0 },
    sampleLoading: false,
    categoryOptions: [{ value: 'all', label: '全部品类' }].concat(CATEGORIES.map((c) => ({ value: c, label: CATEGORY_LABEL[c] }))),
    viewItems: [],
    showAdd: false,
    addMode: 'single',
    singleDraft: { image: '', name: '', category: 'top', color: '', status: 'active', price: '', seasons: seasonViews([]), tags: '', care: '' },
    multiDraft: { image: '', note: '', result: null, items: [] },
    detail: null,
    verify: { active: false, target: null, images: [], note: '', persona: 'spicy', session: null },
    verifyReturn: { show: false, amount: '', pitfalls: [] },
  },

  onShow() {
    this.loadItems();
  },

  loadItems() {
    api.request({ path: '/api/wardrobe' }).then((list) => {
      const decorated = (list || []).map((it) => Object.assign({}, it, {
        _url: api.resolveImageUrl(it.image_url),
        statusLabel: STATUS_LABEL[it.status] || it.status,
        categoryLabel: CATEGORY_LABEL[it.category] || it.category,
        priceText: fenToYuan(it.paid_price_fen),
        daysLeft: daysLeft(it.return_deadline),
        tagsText: (it.tags || []).join('、'),
      }));
      const counts = { daily: 0, active: 0, idle: 0, pending_verify: 0, returned_archived: 0 };
      decorated.forEach((it) => {
        if (it.status === 'returned' || it.status === 'archived') {
          counts.returned_archived += 1;
        } else {
          counts.daily += 1;
          if (counts[it.status] !== undefined) counts[it.status] += 1;
        }
      });
      this.setData({ items: decorated, counts });
      this.applyFilter();
    }).catch(() => {});
  },

  applyFilter() {
    const { items, statusFilter, categoryFilter } = this.data;
    const view = (items || []).filter((it) => {
      if (statusFilter === 'all') {
        if (it.status === 'returned' || it.status === 'archived') return false;
      } else if (statusFilter === 'returned_archived') {
        if (it.status !== 'returned' && it.status !== 'archived') return false;
      } else if (it.status !== statusFilter) {
        return false;
      }
      if (categoryFilter !== 'all' && it.category !== categoryFilter) return false;
      return true;
    });
    this.setData({ viewItems: view });
  },

  setStatusFilter(e) {
    this.setData({ statusFilter: e.currentTarget.dataset.v }, () => this.applyFilter());
  },
  setCategoryFilter(e) {
    this.setData({ categoryFilter: e.currentTarget.dataset.v }, () => this.applyFilter());
  },

  // ---- 录衣服 ----
  openAdd(e) {
    this.setData({ showAdd: true, addMode: e.currentTarget.dataset.m || 'single' });
  },
  closeAdd() { this.setData({ showAdd: false }); },
  switchAddMode(e) { this.setData({ addMode: e.currentTarget.dataset.m }); },

  chooseSingleImage() {
    wx.chooseMedia({
      count: 1,
      mediaType: ['image'],
      success: (res) => this.setData({ 'singleDraft.image': res.tempFiles[0].tempFilePath }),
    });
  },
  onSingleName(e) { this.setData({ 'singleDraft.name': e.detail.value }); },
  onSingleColor(e) { this.setData({ 'singleDraft.color': e.detail.value }); },
  onSinglePrice(e) { this.setData({ 'singleDraft.price': e.detail.value }); },
  onSingleTags(e) { this.setData({ 'singleDraft.tags': e.detail.value }); },
  onSingleCare(e) { this.setData({ 'singleDraft.care': e.detail.value }); },
  setSingleCategory(e) { this.setData({ 'singleDraft.category': e.currentTarget.dataset.c }); },
  setSingleStatus(e) { this.setData({ 'singleDraft.status': e.currentTarget.dataset.s }); },
  toggleSeason(e) {
    const i = e.currentTarget.dataset.i;
    this.setData({ ['singleDraft.seasons[' + i + '].on']: !this.data.singleDraft.seasons[i].on });
  },

  submitSingle() {
    const d = this.data.singleDraft;
    if (!d.image || !d.name) {
      wx.showToast({ title: '请上传图片并填写名称', icon: 'none' });
      return;
    }
    wx.showLoading({ title: '保存中' });
    api.uploadImage(d.image).then((img) => {
      return api.request({
        path: '/api/wardrobe',
        method: 'POST',
        data: {
          name: d.name,
          image_id: img.image_id,
          category: d.category,
          color: d.color,
          seasons: d.seasons.filter((s) => s.on).map((s) => s.text),
          tags: d.tags ? d.tags.split(/[,，]/).map((t) => t.trim()).filter(Boolean) : [],
          care_note: d.care,
          status: d.status,
          paid_price_fen: yuanToFen(d.price),
          return_deadline: d.status === 'pending_verify' ? defaultDeadline(7) : null,
        },
      });
    }).then(() => {
      wx.hideLoading();
      this.setData({ showAdd: false, singleDraft: { image: '', name: '', category: 'top', color: '', status: 'active', price: '', seasons: seasonViews([]), tags: '', care: '' } });
      this.loadItems();
      wx.showToast({ title: '已入库', icon: 'success' });
    }).catch((err) => {
      wx.hideLoading();
      wx.showToast({ title: err.message || '保存失败', icon: 'none' });
    });
  },

  chooseMultiImage() {
    wx.chooseMedia({
      count: 1,
      mediaType: ['image'],
      success: (res) => {
        this._multiRev = (this._multiRev || 0) + 1;
        this.setData({ 'multiDraft.image': res.tempFiles[0].tempFilePath, 'multiDraft.result': null, 'multiDraft.items': [] });
      },
    });
  },
  fillMultiSample() {
    if (this.data.sampleLoading) return;
    this._multiRev = (this._multiRev || 0) + 1;
    const expectedRev = this._multiRev;
    this.setData({ sampleLoading: true });
    wx.showLoading({ title: '加载平铺样图' });
    api.downloadTempFiles(['/uploads/demo/flatlay_3items.jpg'])
      .then((paths) => {
        wx.hideLoading();
        if (this._multiRev !== expectedRev) {
          this.setData({ sampleLoading: false });
          return;
        }
        this.setData({
          sampleLoading: false,
          'multiDraft.image': paths[0],
          'multiDraft.note': '换季整理平铺合照：T恤 + 阔腿裤 + 直筒半裙',
          'multiDraft.result': null,
          'multiDraft.items': [],
        });
        wx.showToast({ title: '已装填3件平铺照，点自动拆分即可', icon: 'none' });
      })
      .catch((err) => {
        wx.hideLoading();
        this.setData({ sampleLoading: false });
        wx.showToast({ title: (err && err.message) || '样图加载失败', icon: 'none' });
      });
  },
  onMultiNote(e) {
    this._multiRev = (this._multiRev || 0) + 1;
    this.setData({ 'multiDraft.note': e.detail.value });
  },
  analyzeMulti() {
    const d = this.data.multiDraft;
    if (!d.image) {
      wx.showToast({ title: '请先上传一张平铺合照', icon: 'none' });
      return;
    }
    wx.showLoading({ title: '识别多件边界' });
    api.uploadImage(d.image).then((img) => {
      return api.request({
        path: '/api/wardrobe/analyze-multi',
        method: 'POST',
        data: { image_id: img.image_id, note: d.note },
        timeout: 60000,
      });
    }).then((res) => {
      wx.hideLoading();
      const items = (res.items || []).map((it) => ({
        draft_id: it.draft_id,
        name: it.name,
        originalName: it.name,
        category: it.category,
        color: it.color,
        seasons: it.seasons || [],
        tags: it.tags || [],
        _url: api.resolveImageUrl(it.crop_image_url),
        needs_review: it.needs_review,
        warnings: it.warnings || [],
        selected: true,
        status: 'active',
        deadline: '',
      }));
      this.setData({ 'multiDraft.result': res, 'multiDraft.items': items });
    }).catch((err) => {
      wx.hideLoading();
      wx.showToast({ title: err.message || '识别失败', icon: 'none' });
    });
  },
  toggleMultiItem(e) {
    const i = e.currentTarget.dataset.i;
    this.setData({ ['multiDraft.items[' + i + '].selected']: !this.data.multiDraft.items[i].selected });
  },
  onMultiItemName(e) {
    const i = e.currentTarget.dataset.i;
    this.setData({ ['multiDraft.items[' + i + '].name']: e.detail.value });
  },
  setMultiItemStatus(e) {
    const i = e.currentTarget.dataset.i;
    this.setData({ ['multiDraft.items[' + i + '].status']: e.currentTarget.dataset.s });
  },

  confirmMulti() {
    const selected = this.data.multiDraft.items.filter((it) => it.selected);
    if (!selected.length) {
      wx.showToast({ title: '请至少勾选一件', icon: 'none' });
      return;
    }
    wx.showLoading({ title: '入库中' });
    api.request({
      path: '/api/wardrobe/multi/confirm',
      method: 'POST',
      data: { draft_ids: selected.map((it) => it.draft_id) },
    }).then((res) => {
      const ids = res.created_item_ids || [];
      const edits = selected
        .map((it, i) => ({ id: ids[i], it }))
        .filter((p) => p.id)
        .map((p) => {
          const body = {};
          if (p.it.name !== p.it.originalName) body.name = p.it.name;
          if (p.it.status !== 'active') {
            body.status = p.it.status;
            if (p.it.status === 'pending_verify') {
              body.return_deadline = p.it.deadline || defaultDeadline(7);
            }
          }
          return Object.keys(body).length ? { id: p.id, body } : null;
        })
        .filter(Boolean);
      return Promise.all(edits.map((e2) => api.request({ path: '/api/wardrobe/' + e2.id, method: 'PUT', data: e2.body })));
    }).then(() => {
      wx.hideLoading();
      this.setData({ showAdd: false, multiDraft: { image: '', note: '', result: null, items: [] } });
      this.loadItems();
      wx.showToast({ title: '已入库', icon: 'success' });
    }).catch((err) => {
      wx.hideLoading();
      wx.showToast({ title: err.message || '入库失败', icon: 'none' });
    });
  },

  // ---- 单品详情 ----
  openDetail(e) {
    const id = e.currentTarget.dataset.id;
    const item = this.data.items.find((it) => it.id === id);
    if (item) this.setData({ detail: item });
  },
  previewDetailImage() {
    if (this.data.detail && this.data.detail._url) {
      wx.previewImage({ current: this.data.detail._url, urls: [this.data.detail._url] });
    }
  },
  closeDetail() { this.setData({ detail: null }); },

  changeStatus(e) {
    const st = e.currentTarget.dataset.s;
    const item = this.data.detail;
    if (!item) return;
    wx.showLoading({ title: '更新中' });
    api.request({ path: '/api/wardrobe/' + item.id, method: 'PUT', data: { status: st } }).then(() => {
      wx.hideLoading();
      this.setData({ detail: null });
      this.loadItems();
    }).catch((err) => {
      wx.hideLoading();
      wx.showToast({ title: err.message || '更新失败', icon: 'none' });
    });
  },

  startRescue() {
    const item = this.data.detail;
    if (!item) return;
    getApp().globalData.consultIntent = { mode: 'rescue', item };
    wx.switchTab({ url: '/pages/consult/index' });
  },

  undoReturn() {
    const item = this.data.detail;
    if (!item) return;
    wx.showModal({
      title: '撤销退货',
      content: '将该单品恢复为常穿主力，并作废对应退货止损记录？',
      success: (r) => {
        if (!r.confirm) return;
        api.request({
          path: '/api/wardrobe/' + item.id + '/undo-return',
          method: 'POST',
          data: { expected_item_version: item.version },
          header: { 'Idempotency-Key': api.newIdempotencyKey() },
        }).then(() => {
          getApp().globalData.profileDirty = true;
          getApp().globalData.sessionsDirty = true;
          this.setData({ detail: null });
          this.loadItems();
          wx.showToast({ title: '已恢复为主力', icon: 'success' });
        }).catch((err) => wx.showToast({ title: err.message || '操作失败', icon: 'none' }));
      },
    });
  },

  // ---- 到货终审 ----
  startVerify() {
    const item = this.data.detail;
    this.setData({ verify: { active: true, target: item, images: [], note: '', persona: 'spicy', session: null } });
  },
  closeVerify() { this.setData({ 'verify.active': false }); },
  chooseTryonImage() {
    const left = 2 - this.data.verify.images.length;
    wx.chooseMedia({
      count: left,
      mediaType: ['image'],
      success: (res) => {
        const paths = res.tempFiles.map((f) => f.tempFilePath);
        this.setData({ 'verify.images': this.data.verify.images.concat(paths) });
      },
    });
  },
  onVerifyNote(e) { this.setData({ 'verify.note': e.detail.value }); },
  setVerifyPersona(e) { this.setData({ 'verify.persona': e.currentTarget.dataset.p }); },
  submitVerify() {
    const v = this.data.verify;
    if (!v.target || !v.images.length) {
      wx.showToast({ title: '请先上传 1~2 张试穿图', icon: 'none' });
      return;
    }
    wx.showLoading({ title: '终审中' });
    api.uploadImages(v.images).then((ids) => {
      const ok = ids.filter(Boolean);
      if (!ok.length) throw { message: '试穿图上传失败' };
      return api.request({
        path: '/api/consult/verify-arrival',
        method: 'POST',
        data: {
          request_id: api.newRequestId(),
          wardrobe_item_id: v.target.id,
          tryon_image_ids: ok.map((x) => x.image_id),
          persona: v.persona,
          note: v.note,
        },
        timeout: 60000,
      });
    }).then((session) => {
      wx.hideLoading();
      getApp().globalData.sessionsDirty = true;
      this.setData({ 'verify.session': session });
    }).catch((err) => {
      wx.hideLoading();
      wx.showToast({ title: err.message || '终审失败', icon: 'none' });
    });
  },

  verifyKeep() {
    const v = this.data.verify;
    this.submitVerifyDecision({ action: 'keep_arrival', expected_version: v.session.version, expected_item_version: v.target.version });
  },
  verifyReturn() {
    const card = this.data.verify.session.verdict_card || {};
    this.setData({
      'verifyReturn.show': true,
      'verifyReturn.amount': v_blank(card.detected_price_fen),
      'verifyReturn.pitfalls': (card.suggested_pitfalls || []).map((t) => ({ text: t, on: false })),
    });
  },
  verifyReturnClose() { this.setData({ 'verifyReturn.show': false }); },
  onReturnAmount(e) { this.setData({ 'verifyReturn.amount': e.detail.value }); },
  toggleReturnPitfall(e) {
    const i = e.currentTarget.dataset.i;
    this.setData({ ['verifyReturn.pitfalls[' + i + '].on']: !this.data.verifyReturn.pitfalls[i].on });
  },
  submitVerifyReturn() {
    const v = this.data.verify;
    this.submitVerifyDecision({
      action: 'return_arrival',
      expected_version: v.session.version,
      expected_item_version: v.target.version,
      amount_fen: yuanToFen(this.data.verifyReturn.amount),
      confirmed_pitfalls: this.data.verifyReturn.pitfalls.filter((p) => p.on).map((p) => p.text),
    });
  },

  submitVerifyDecision(payload) {
    api.request({
      path: '/api/consult/' + this.data.verify.session.id + '/decision',
      method: 'POST',
      data: payload,
      header: { 'Idempotency-Key': api.newIdempotencyKey() },
    }).then(() => {
      const app = getApp();
      app.globalData.profileDirty = true;
      app.globalData.sessionsDirty = true;
      wx.showToast({ title: '已完成', icon: 'success' });
      this.setData({ 'verify.active': false, 'verifyReturn.show': false, detail: null });
      this.loadItems();
    }).catch((err) => wx.showToast({ title: err.message || '操作失败', icon: 'none' }));
  },
});

function v_blank(fen) {
  return fen === null || fen === undefined ? '' : String(fen / 100);
}
