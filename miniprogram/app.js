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
    this.globalData.demoMode = api.isDemo;
  },
});
