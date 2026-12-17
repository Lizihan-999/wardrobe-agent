const cfg = require('./config');

function baseUrl() {
  return String(cfg.BASE_URL || '').replace(/\/+$/, '');
}

const BASE_URL = baseUrl();

// 开发版只连接回环演示服务。内测包必须通过 HTTPS，令牌只保存在本次运行的内存中。
const isDemo = /^http:\/\/127\.0\.0\.1:\d+$/.test(BASE_URL);
let token = '';
let generation = 0;
let resetting = false;
const media = new Map();

function reset() {
  if (resetting) return;
  resetting = true;
  token = '';
  generation++;
  media.clear();
  try {
    const app = getApp();
    if (app && app.globalData) {
      app.globalData.consultIntent = null;
      app.globalData.wardrobeDirty = false;
      app.globalData.profileDirty = false;
      app.globalData.sessionsDirty = false;
    }
    wx.reLaunch({ url: '/pages/entry/index' });
  } finally {
    Promise.resolve().then(() => { resetting = false; });
  }
}

function login(invite) {
  return new Promise((resolve, reject) => {
    wx.login({
      success: (r) => r.code ? resolve(r.code) : reject({ message: '无法获取微信登录凭证' }),
      fail: () => reject({ message: '微信登录失败' }),
    });
  }).then((code) => request({
    path: '/api/account/login', method: 'POST', data: { code, invite },
  })).then((res) => {
    if (!res.token) throw { message: '登录失败' };
    token = res.token;
    resetting = false;
    media.clear();
    generation++;
  });
}

function resolveImageUrl(path) {
  if (!path) return '';
  if (isDemo) return path[0] === '/' ? baseUrl() + path : path;
  return media.get(path) || '';
}

function downloadPrivate(path, current) {
  if (media.has(path)) return Promise.resolve();
  return new Promise((resolve) => wx.downloadFile({
    url: baseUrl() + path,
    header: { Authorization: 'Bearer ' + token },
    timeout: 15000,
    success(r) {
      if (generation !== current) return;
      if (r.statusCode === 401) reset();
      if (r.statusCode === 200 && r.tempFilePath) media.set(path, r.tempFilePath);
    },
    complete: () => resolve(),
  }));
}

// 小程序 image 标签不能附带 Authorization，预取当前视图需要的图片供本地展示。
async function loadMedia(data, path, current) {
  if (!data || isDemo || path.startsWith('/api/profile') || path === '/api/upload') return;
  const paths = new Set();
  function walk(v, field) {
    if (typeof v === 'string' && /image_urls?$/.test(field) && /^\/uploads\/[a-zA-Z0-9_/-]+\.jpg$/.test(v)) {
      paths.add(v);
    } else if (Array.isArray(v)) v.forEach(x => walk(x, field));
    else if (v && typeof v === 'object') Object.keys(v).forEach(k => walk(v[k], k));
  }
  if (path === '/api/consult' && Array.isArray(data)) {
    data.forEach(item => walk(item.cover_image_url, 'cover_image_url'));
  } else walk(data, '');
  const queue = Array.from(paths);
  async function worker() {
    while (queue.length && generation === current) await downloadPrivate(queue.shift(), current);
  }
  await Promise.all([worker(), worker(), worker()]);
}

function request(options) {
  const { path, method = 'GET', data, header = {}, timeout = 30000, filePath, formData } = options;
  const current = generation;
  const urlBase = baseUrl();
  const anonymous = path === '/api/health' || path === '/api/account/login';
  if (!isDemo && !urlBase.startsWith('https://')) return Promise.reject({ message: '内测服务需使用 HTTPS' });
  if (!isDemo && !anonymous && !token) {
    reset();
    return Promise.reject({ message: '请先登录' });
  }
  return new Promise((resolve, reject) => {
    const headers = Object.assign(filePath ? {} : { 'Content-Type': 'application/json' }, header);
    if (!anonymous && token) headers.Authorization = 'Bearer ' + token;
    const params = {
      url: urlBase + path, timeout, header: headers,
      success(res) {
        if (generation !== current) return reject({ message: '当前会话已结束' });
        let body;
        try { body = typeof res.data === 'string' ? JSON.parse(res.data) : res.data; }
        catch (e) {
          if (res.statusCode >= 400) {
            if (res.statusCode === 401 && !anonymous) reset();
            const msg = res.statusCode === 413
              ? '上传内容过大，超出限制'
              : res.statusCode === 429
                ? '请求过于频繁，请稍后再试'
                : '服务暂时不可用 (' + res.statusCode + ')';
            return reject({ statusCode: res.statusCode, message: msg, retryable: res.statusCode >= 500 });
          }
          return reject({ statusCode: res.statusCode, message: '服务响应解析失败' });
        }
        if (res.statusCode >= 200 && res.statusCode < 300) {
          loadMedia(body, path, current).then(() => {
            if (current === generation) resolve(body);
            else reject({ message: '当前会话已结束' });
          }, reject);
        } else {
          if (res.statusCode === 401 && !anonymous) reset();
          reject(Object.assign({ message: '请求失败 ' + res.statusCode, statusCode: res.statusCode },
            (body && body.error) || {}));
        }
      },
      fail: () => reject({ code: 'NETWORK_ERROR', statusCode: 0, message: '连接失败，请检查网络后重试' }),
    };
    if (filePath) wx.uploadFile(Object.assign(params, { filePath, name: 'file', formData: formData || {} }));
    else wx.request(Object.assign(params, { method, data }));
  });
}

function uploadImage(filePath) {
  return request({ path: '/api/upload', filePath, timeout: 60000 });
}

function uploadChart(filePath, target) {
  return request({ path: '/api/profile/extract-size-chart', filePath, formData: { target_type: target }, timeout: 60000 });
}

// 并发上限 3；单张失败独立重试 1 次；返回与入参等长数组（成功为图片对象，失败为 null）
function uploadImages(filePaths, onError) {
  const current = generation;
  const results = new Array(filePaths.length);
  let cursor = 0;
  const CONCURRENCY = 3;

  function uploadOne(index, retried) {
    return uploadImage(filePaths[index]).then(
      (img) => {
        results[index] = img;
      },
      (err) => {
        if (current !== generation) throw { message: '当前会话已结束' };
        if (!retried && (err.statusCode === 0 || err.retryable)) return uploadOne(index, true);
        if (onError) onError(err);
        results[index] = null;
      }
    );
  }

  function worker() {
    const index = cursor++;
    if (index >= filePaths.length) return Promise.resolve();
    return uploadOne(index, false).then(worker);
  }

  const workers = [];
  for (let i = 0; i < Math.min(CONCURRENCY, filePaths.length); i++) workers.push(worker());
  return Promise.all(workers).then(() => results);
}

// 同一份草稿重试沿用请求号和已上传的图片，网络中断时由后端找回原结果。
async function analyzeDraft(owner, path, draft, build) {
  const key = JSON.stringify([path, draft]);
  if (!owner._pending || owner._pending.key !== key) {
    owner._pending = { key, id: newRequestId(), files: [] };
  }
  const pending = owner._pending;
  const remaining = draft.paths.map((file, i) => ({file, i})).filter(x => !pending.files[x.i]);
  if (remaining.length) {
    let failure;
    const results = await uploadImages(remaining.map(x => x.file), err => { failure = err; });
    remaining.forEach((x, i) => { pending.files[x.i] = results[i]; });
    if (results.some(r => !r)) {
      if (failure && failure.statusCode) throw failure;
      throw { message: '部分图片上传失败，请重试' };
    }
  }
  const data = Object.assign(build(pending.files.map(x => x.image_id)), { request_id: pending.id });
  const result = await request({ path, data, method: 'POST', timeout: 60000 });
  if (owner._pending === pending) owner._pending = null;
  return result;
}

function newRequestId() {
  return 'req_' + Date.now().toString(36) + '_' + Math.random().toString(36).slice(2, 10);
}

function newIdempotencyKey() {
  return 'idem_' + Date.now().toString(36) + '_' + Math.random().toString(36).slice(2, 10);
}

// 将后端静态图片下载为小程序本地临时文件（返回 { promise, abort } 支持批量取消）
function startDownloadTempFile(imagePath) {
  const url = resolveImageUrl(imagePath);
  if (!url) {
    return {
      promise: Promise.reject({ code: 'INVALID_URL', message: '样衣图片地址为空' }),
      abort: function () {},
    };
  }
  let task = null;
  let aborted = false;
  const promise = new Promise((resolve, reject) => {
    task = wx.downloadFile({
      url,
      timeout: 30000,
      success(res) {
        if (aborted) {
          reject({ code: 'ABORTED', message: '下载已取消' });
          return;
        }
        if (res.statusCode >= 200 && res.statusCode < 300 && res.tempFilePath) {
          resolve(res.tempFilePath);
        } else {
          reject({ code: 'DOWNLOAD_FAILED', message: '样衣图片加载失败 ' + res.statusCode });
        }
      },
      fail() {
        reject({
          code: aborted ? 'ABORTED' : 'NETWORK_ERROR',
          message: aborted ? '下载已取消' : '样衣图片下载失败，请确认后端已启动',
        });
      },
    });
  });
  return {
    promise,
    abort: function () {
      aborted = true;
      if (task && typeof task.abort === 'function') {
        try {
          task.abort();
        } catch (e) {}
      }
    },
  };
}

function downloadTempFile(imagePath) {
  return startDownloadTempFile(imagePath).promise;
}

// 批量下载：任一失败立即 abort 其余未完成下载，且必须等全部底层请求彻底 settle 后才返回，杜绝并发重叠
function downloadTempFiles(imagePaths) {
  const paths = imagePaths || [];
  if (!paths.length) return Promise.resolve([]);
  const jobs = paths.map((p) => startDownloadTempFile(p));
  let firstError = null;
  const settled = jobs.map((job, idx) =>
    job.promise.then(
      (val) => ({ ok: true, idx, val }),
      (err) => {
        if (!firstError) {
          firstError = err;
          jobs.forEach((other, j) => {
            if (j !== idx) other.abort();
          });
        }
        return { ok: false, idx, err };
      }
    )
  );
  return Promise.all(settled).then((outcomes) => {
    if (firstError) return Promise.reject(firstError);
    const out = new Array(paths.length);
    outcomes.forEach((o) => {
      out[o.idx] = o.val;
    });
    return out;
  });
}

// 分析超时/切后台中断后，用 request_id 找回已完成会话
function fetchByRequest(requestId) {
  return request({ path: '/api/consult/by-request/' + encodeURIComponent(requestId) });
}

module.exports = {
  BASE_URL, analyzeDraft, isDemo, login, reset, uploadChart,
  resolveImageUrl,
  request,
  uploadImage,
  uploadImages,
  downloadTempFile,
  downloadTempFiles,
  newRequestId,
  newIdempotencyKey,
  fetchByRequest,
};
