const { BASE_URL } = require('./config');

// 后端返回的图片路径统一转成可显示 URL（/uploads/... -> http://127.0.0.1:8000/uploads/...）
function resolveImageUrl(path) {
  if (!path) return '';
  if (/^https?:\/\//.test(path)) return path;
  if (path[0] === '/') return BASE_URL + path;
  return path;
}

function request(options) {
  const { path, method = 'GET', data, header = {}, timeout = 30000 } = options;
  return new Promise((resolve, reject) => {
    wx.request({
      url: BASE_URL + path,
      method,
      data,
      timeout,
      header: Object.assign({ 'Content-Type': 'application/json', 'X-User-Id': '1' }, header),
      success(res) {
        let payload;
        try {
          payload = typeof res.data === 'string' ? JSON.parse(res.data) : res.data;
        } catch (e) {
          reject({ code: 'INVALID_RESPONSE', message: '服务响应解析失败', statusCode: res.statusCode });
          return;
        }
        if (res.statusCode >= 200 && res.statusCode < 300) {
          resolve(payload);
        } else {
          const err = (payload && payload.error) || {};
          reject({
            code: err.code || 'HTTP_ERROR',
            message: err.message || '请求失败 ' + res.statusCode,
            statusCode: res.statusCode,
            retryable: !!err.retryable,
            details: err.details,
            request_id: err.request_id,
          });
        }
      },
      fail() {
        reject({ code: 'NETWORK_ERROR', message: '网络异常，请确认后端已启动', statusCode: 0 });
      },
    });
  });
}

function uploadImage(filePath, name, formData) {
  return new Promise((resolve, reject) => {
    wx.uploadFile({
      url: BASE_URL + '/api/upload',
      filePath,
      name: name || 'file',
      formData: formData || {},
      header: { 'X-User-Id': '1' },
      timeout: 60000,
      success(res) {
        let payload;
        try {
          payload = JSON.parse(res.data);
        } catch (e) {
          reject({ code: 'INVALID_RESPONSE', message: '上传响应解析失败', statusCode: res.statusCode });
          return;
        }
        if (res.statusCode >= 200 && res.statusCode < 300) {
          resolve(payload);
        } else {
          const err = payload.error || {};
          reject({ code: err.code || 'HTTP_ERROR', message: err.message || '上传失败', statusCode: res.statusCode });
        }
      },
      fail() {
        reject({ code: 'NETWORK_ERROR', message: '上传失败，请检查网络', statusCode: 0 });
      },
    });
  });
}

// 并发上限 3；单张失败独立重试 1 次；返回与入参等长数组（成功为图片对象，失败为 null）
function uploadImages(filePaths) {
  const results = new Array(filePaths.length);
  let cursor = 0;
  const CONCURRENCY = 3;

  function uploadOne(index, retried) {
    return uploadImage(filePaths[index]).then(
      (img) => {
        results[index] = img;
      },
      () => {
        if (!retried) return uploadOne(index, true);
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
  BASE_URL,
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
