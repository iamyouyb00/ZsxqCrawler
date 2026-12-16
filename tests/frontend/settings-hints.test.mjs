import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

const SRC = resolve(dirname(fileURLToPath(import.meta.url)), '..', '..', 'frontend', 'src');

function read(relative) {
  return readFileSync(join(SRC, relative), 'utf8');
}

/**
 * 每个可调参数旁边都必须有一句「改它会怎样」的说明。
 * 这里用静态断言兜住：找到控件标签后，往后 1600 个字符内必须出现说明段落
 * （text-xs + muted-foreground / text-gray-500 / text-slate-500 之一）。
 */
const HINT_MARKERS = ['text-xs text-muted-foreground', 'text-xs text-gray-500', 'text-[11px] text-slate-500', 'text-xs leading-5 text-slate-500'];

function assertHintAfter(file, anchor, label = anchor) {
  const source = read(file);
  // 只认真正的控件标签，避免命中 `{/* xxx */}` 注释或 toast 文案里的同名文字。
  const escaped = anchor.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const match = new RegExp(`<(?:Label|label|span)[^>]*>\\s*${escaped}`).exec(source);
  // 勾选项的标题有时是裸文本（<input/> 后面的文字），这种情况退回纯文本定位。
  const start = match ? match.index + match[0].length : source.indexOf(anchor) + anchor.length;
  assert.ok(match || source.includes(anchor), `${file} 缺少控件「${label}」`);
  // 只在这一项自己的片段里找说明：到下一个控件标签为止。
  const rest = source.slice(start);
  const nextLabel = rest.search(/<(?:Label|label)\b/);
  const segment = nextLabel >= 0 ? rest.slice(0, nextLabel) : rest.slice(0, 2000);
  const hasHint = HINT_MARKERS.some((marker) => segment.includes(marker));
  assert.ok(hasHint, `${file} 的「${label}」缺少作用说明`);
}

test('采集设置：每个参数都写明改动后的作用', () => {
  const file = 'components/CrawlSettingsDialog.tsx';
  assertHintAfter(file, '采集完成后自动入库图片');
  assertHintAfter(file, '间隔模式');
  assertHintAfter(file, '页面采集间隔范围');
  assertHintAfter(file, '长休眠间隔范围');
  assertHintAfter(file, '长休眠触发页数');
  assertHintAfter(file, '轻量同步窗口');
  assertHintAfter(file, '快速配置');

  const source = read(file);
  assert.ok(source.includes('固定：始终使用区间中点'), '间隔模式需要解释固定间隔取中点');
});

test('下载设置：每个参数都写明作用，且不再有改了不生效的重复控件', () => {
  const file = 'components/DownloadSettingsDialog.tsx';
  assertHintAfter(file, '间隔模式');
  assertHintAfter(file, '下载间隔范围');
  assertHintAfter(file, '长休眠间隔范围');
  assertHintAfter(file, '多少文件触发一次长休眠');
  assertHintAfter(file, '快速配置');

  const source = read(file);
  // 「每批文件数量」曾是一个独立输入框，但后端只认 long_delay_interval，
  // 保存时根本没带它 —— 属于「改了没作用」的控件，必须合并掉。
  assert.equal(source.includes('<Label htmlFor="filesPerBatch">每批文件数量</Label>'), false,
    '仍存在与 long_delay_interval 重复的「每批文件数量」控件');
  assert.ok(source.includes('这个值就是全局设置里的「每批文件数量」'), '合并后要说明它与每批文件数是同一个数');
});

test('下载设置卡片传入真实值而不是写死 10', () => {
  const source = read('components/CollectionPacingCards.tsx');
  assert.equal(source.includes('filesPerBatch={10}'), false, 'filesPerBatch 仍是写死的 10，界面会显示错值');
  assert.ok(source.includes('filesPerBatch={downloadSettings.long_delay_interval}'), '应从后端 long_delay_interval 取值');
  assert.equal(source.includes('onSettingsChange={() => undefined}'), false, '保存后卡片必须刷新，不能忽略回调');
});

test('后台刷新与探测：13 个参数都有 hint 且说明包含调大/调小的后果', () => {
  const source = read('components/RuntimeSettingsDialog.tsx');
  const hints = source.match(/hint: '[^']+'/g) || [];
  assert.ok(hints.length >= 11, `数字参数说明不足：${hints.length}`);
  const effectHints = hints.filter((item) => item.includes('调大') || item.includes('调小'));
  assert.ok(effectHints.length >= 8, `说明里缺少「调大/调小会怎样」：${effectHints.length}`);
  assert.ok(source.includes('1 秒 = 1000 毫秒'), '毫秒/秒单位必须写明');
  assert.ok(source.includes('窗口隐藏时暂停轮询'), '隐藏暂停开关需要说明');
  assert.ok(source.includes('探测与采集共用出网闸门'), '闸门开关需要说明');
});

test('定时采集：四个开关各自说明作用', () => {
  const source = read('components/SchedulePanel.tsx');
  assert.ok(source.includes('· 采集最新数据：'), '缺少「采集最新数据」的作用说明');
  assert.ok(source.includes('· 下载文件：'), '缺少「下载文件」的作用说明');
  assert.ok(source.includes('· 保留采集日志：'), '缺少「保留采集日志」的作用说明');
  assert.ok(source.includes('· 启动时补跑：'), '缺少「启动时补跑」的作用说明');
  assertHintAfter('components/SchedulePanel.tsx', '每天的时间段');
  assertHintAfter('components/SchedulePanel.tsx', '随机触发间隔');
  assertHintAfter('components/SchedulePanel.tsx', '每个时段采集次数');
});

test('调试设置：底层运行参数说明到位', () => {
  const file = 'components/DebugSettingsDialog.tsx';
  assertHintAfter(file, '最小请求延迟');
  assertHintAfter(file, '最大请求延迟');
  assertHintAfter(file, '长休眠间隔（请求数）');
  assertHintAfter(file, '时间校正');
  assertHintAfter(file, '开启调试日志');
  assertHintAfter(file, '下载目录');
  assertHintAfter(file, '自定义数据库路径');
});

test('按时间/页数采集：模式与每页数量都说明作用', () => {
  assertHintAfter('components/CrawlLatestDialog.tsx', '采集方式');
  assertHintAfter('components/CrawlLatestDialog.tsx', '每页数量');
  const groupPage = read('app/group/page.tsx');
  assert.ok(groupPage.includes('本次往更早（历史）或更新（增量）翻多少页'), '采集页数缺少作用说明');
  assert.ok(groupPage.includes('每页向平台要多少条话题'), '每页数量缺少作用说明');
});