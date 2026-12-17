const api = require('../../utils/api');

Page({
  data: { busy: true, error: '', invite: '', model: '', ready: false, agreed: false },
  onLoad() { this.connect(); },
  connect() {
    this.setData({ busy: true, error: '' });
    api.request({ path: '/api/health', timeout: 8000 }).then((info) => {
      if (!info || info.status !== 'ok' || info.demo_mode !== api.isDemo || (!api.isDemo && !info.model)) throw { message: '环境配置不一致，已停止连接' };
      getApp().globalData.demoMode = api.isDemo;
      if (api.isDemo) {
        wx.switchTab({ url: '/pages/consult/index' });
      } else {
        this.setData({ model: info.model, ready: true, busy: false });
      }
    }).catch((err) => this.setData({ busy: false, error: err.message || '连接失败' }));
  },
  inputInvite(e) { this.setData({ invite: e.detail.value }); },
  consent(e) { this.setData({ agreed: e.detail.value.length > 0 }); },
  enter() {
    if (this.data.busy || !this.data.agreed || !this.data.invite.trim()) return;
    this.setData({ busy: true, error: '' });
    api.login(this.data.invite.trim()).then(() => {
      this.setData({ invite: '', busy: false });
      wx.switchTab({ url: '/pages/consult/index' });
    }).catch((err) => this.setData({ busy: false, error: err.message || '登录失败，请重新尝试' }));
  },
});
