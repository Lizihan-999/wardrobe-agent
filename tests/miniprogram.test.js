// 微信接口用本地桩替代，直接执行小程序源文件。node --test tests/miniprogram.test.js
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const host = 'https://wardrobe.example.com';
require('../miniprogram/utils/config').BASE_URL = host;
const api = require('../miniprogram/utils/api');
const app = { globalData: {} };
global.getApp = () => app;
const defs = {};
for (const page of ['consult', 'entry', 'profile', 'wardrobe']) {
  global.Page = def => { defs[page] = def; };
  require('../miniprogram/pages/' + page + '/index');
}
let card;
global.Component = def => { card = def; };
require('../miniprogram/components/verdict-card/index');
function mount(def) {
  return {
    ...def, ...def.methods, data: structuredClone(def.data),
    setData(patch) {
      for (const [name, value] of Object.entries(patch)) {
        const keys = name.replace(/\[(\d+)\]/g, '.$1').split('.');
        const last = keys.pop();
        keys.reduce((p, key) => p[key], this.data)[last] = value;
      }
    },
  };
}

const tick = () => new Promise(resolve => setImmediate(resolve));
const event = dataset => ({ currentTarget: { dataset } });
async function login() {
  global.wx = {
    login: o => o.success({ code: 'temporary' }),
    request(o) {
      assert.equal(o.url, host + '/api/account/login');
      assert.deepEqual(o.data, { invite: 'invite', code: 'temporary' });
      assert.equal(o.header.Authorization, undefined);
      o.success({ statusCode: 200, data: { token: 'test-token' } });
    },
    reLaunch() {},
  };
  await api.login('invite');
}

test('页面 WXML 引用的事件都有实现', () => {
  for (const [key, def] of Object.entries(defs)) {
    const file = path.join(__dirname, '../miniprogram/pages', key, 'index.wxml');
    const template = fs.readFileSync(file, 'utf8');
    for (const [, method] of template.matchAll(/\s(?:bind|catch):?\w+="(\w+)"/g)) {
      assert.equal(typeof def[method], 'function', key + '/' + method);
    }
  }
});

test('环境不匹配和未同意时不会进入微信登录', async () => {
  global.wx = { request: o => o.success({ statusCode: 200, data: { status: 'ok', demo_mode: true } }) };
  const page = mount(defs.entry);
  page.connect();
  await tick();
  assert.match(page.data.error, /配置不一致/);
  assert.equal(page.data.ready, false);
  page.setData({ invite: 'test-only' });
  page.enter();
  assert.equal(page.data.busy, false);
});

test('私有图片需要凭据，退出后丢弃缓存与过期响应', async () => {
  await login();
  const url = '/uploads/20261215/img_11.jpg';
  let late;
  wx.request = o => {
    assert.equal(o.header.Authorization, 'Bearer test-token');
    o.success({ statusCode: 200, data: { image_url: url } });
  };
  wx.downloadFile = o => {
    assert.equal(o.url, host + url);
    assert.equal(o.header.Authorization, 'Bearer test-token');
    o.success({statusCode: 200, tempFilePath: 'wxfile://photo'});
    o.complete();
  };
  await api.request({ path: '/api/wardrobe/1' });
  assert.equal(api.resolveImageUrl(url), 'wxfile://photo');
  wx.request = o => { late = o; };
  const pending = api.request({ path: '/api/wardrobe/1' });
  api.reset();
  late.success({ statusCode: 200, data: { image_url: url } });
  await assert.rejects(pending, {message:'当前会话已结束'});
  assert.equal(api.resolveImageUrl(url), '');
});

test('复核部分上传失败保留成功图片，分析断网后沿用请求号', async () => {
  await login();
  const owner = {};
  const draft = { paths: ['first', 'second'], wardrobe_item_id: 3 };
  const send = () => api.analyzeDraft(owner, '/api/consult/verify-arrival', draft,
    ids => ({ wardrobe_item_id: 3, tryon_image_ids: ids }));
  const counts = {first: 0, second: 0};
  const calls = [];
  wx.uploadFile = o => {
    assert.equal(o.header.Authorization, 'Bearer test-token');
    counts[o.filePath]++;
    if (o.filePath === 'second' && counts.second <= 2) return o.fail();
    o.success({ statusCode: 200, data: JSON.stringify({image_id: o.filePath}) });
  };
  wx.request = o => {
    calls.push(o.data);
    if (calls.length === 1) return o.fail();
    o.success({statusCode:200, data:{id:88}});
  };
  await assert.rejects(send(), {message:'部分图片上传失败，请重试'});
  assert.equal(calls.length, 0);
  await assert.rejects(send(), {code:'NETWORK_ERROR'});
  assert.equal((await send()).id, 88);
  assert.deepEqual(counts, {first: 1, second: 3});
  assert.deepEqual(calls[0], calls[1]);
  assert.deepEqual(calls[0].tryon_image_ids, draft.paths);
  assert.equal(owner._pending, null);
});

test('额度错误原样提示，不反复重传', async () => {
  await login();
  let count = 0;
  wx.uploadFile = o => {
    count++;
    o.success({statusCode:429, data:'{"error":{"code":"STORAGE_LIMIT","message":"图片已满"}}'});
  };
  await assert.rejects(api.analyzeDraft({}, '/api/consult/analyze', {paths:['file']}, () => ({})),
    {code:'STORAGE_LIMIT',message:'图片已满'});
  assert.equal(count, 1);
});

test('尺码只在确认后合并，缺失值保留原尺寸', async () => {
  await login();
  const page = mount(defs.profile);
  page.data.bottomBenchmark.hip = '92';
  wx.chooseMedia = o => o.success({tempFiles:[{tempFilePath:'chart.png'}]});
  wx.showLoading = wx.hideLoading = () => {};
  wx.uploadFile = o => {
    assert.equal(o.formData.target_type, 'bottom');
    o.success({statusCode:200, data:{ target_type:'bottom', values:{hip:null,waist:71,length:100} }});
  };
  let saves = 0;
  page.saveProfile = () => { saves++; };
  page.chooseSizeChart(event({t:'bottom'}));
  await tick();
  assert.equal(saves, 0);
  assert.equal(page.data.bottomBenchmark.waist, '');
  page.confirmSizeChart();
  assert.equal(saves, 1);
  assert.deepEqual(page.data.bottomBenchmark, {hip:'92',waist:'71',length:'100',note:''});
  assert.equal(page.data.topBenchmark.length, '');
});

test('购买裤装采用下装品类，用户未给退货日则留空', () => {
  const page = mount(defs.consult);
  page.data.session = { mode:'single', version:1, candidate_cards:[{candidate_id:'A', category:'bottom'}] };
  page.decide(event({a:'buy'}));
  let order;
  page.submitDecision = async p => { order = p; };
  page.afterDecision = () => {};
  page.submitBuy();
  assert.equal(order.choices[0].category, 'bottom');
  assert.equal(order.choices[0].return_deadline, null);
});

test('未知或低质量证据不显示精确风险', () => {
  const view = mount(card);
  view.decorate({verdict:'caution', dust_prob:null});
  assert.equal(view.data.risk, '暂无法评估');
  view.decorate({verdict:'caution', dust_prob:0, evidence_quality:'low'});
  assert.equal(view.data.risk, '证据不足');
});

test('只记住手动添加或明确勾选的避雷原因', () => {
  const page = mount(defs.wardrobe);
  page.data.verify.target = {version:1};
  page.data.verify.session = {version:1, verdict_card:{suggested_pitfalls:['没选中', '已选中']}};
  page.verifyReturn();
  page.onReturnReason({detail:{value:'  裤腿太长  '}});
  page.toggleReturnPitfall(event({i:1}));
  let order;
  page.submitVerifyDecision = payload => { order = payload; };
  page.submitVerifyReturn();
  assert.deepEqual(order.confirmed_pitfalls, ['已选中','裤腿太长']);
});

test('多件确认将改名与状态覆盖原子合并提交，非 JSON 错码返回友好提示', async () => {
  await login();
  const page = mount(defs.wardrobe);
  page.data.multiDraft = {
    image: 'flatlay.png',
    note: '',
    result: { warnings: [] },
    items: [
      { draft_id: 'd1', name: '白衬衫(改)', originalName: '白衬衫', category: 'top', status: 'idle', deadline: '', selected: true },
      { draft_id: 'd2', name: '百褶裙', originalName: '百褶裙', category: 'bottom', status: 'active', deadline: '', selected: false },
    ],
  };
  const reqs = [];
  wx.showLoading = wx.hideLoading = () => {};
  wx.showToast = () => {};
  wx.request = o => {
    reqs.push(o);
    if (String(o.url || '').endsWith('/api/wardrobe/multi/confirm')) {
      o.success({ statusCode: 200, data: { created_item_ids: [101], consumed_draft_ids: ['d1'] } });
    } else {
      o.success({ statusCode: 200, data: [] });
    }
  };
  page.confirmMulti();
  await tick();
  assert.equal(reqs.filter(r => r.method === 'PUT').length, 0);
  assert.ok(String(reqs[0].url || '').endsWith('/api/wardrobe/multi/confirm'));
  assert.deepEqual(reqs[0].data, {
    draft_ids: ['d1'],
    overrides: { d1: { name: '白衬衫(改)', status: 'idle' } },
  });
  assert.ok(String(reqs[1].url || '').endsWith('/api/wardrobe'));

  // HTML 网关限流响应不暴露 JSON.parse 解析异常
  wx.request = o => o.success({ statusCode: 429, data: '<html>429 Too Many Requests</html>' });
  await assert.rejects(api.request({ path: '/api/wardrobe' }), { statusCode: 429, message: '请求过于频繁，请稍后再试' });
});
