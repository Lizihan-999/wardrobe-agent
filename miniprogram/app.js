const api = require('./utils/api');

App({
  globalData: {
    consultIntent: null,
    wardrobeDirty: false,
    profileDirty: false,
    sessionsDirty: false,
    demoMode: false,
  },

  onLaunch() {
    api
      .request({ path: '/api/health', timeout: 8000 })
      .then((h) => {
        this.globalData.demoMode = !!h.demo_mode;
      })
      .catch(() => {});
  },
});
