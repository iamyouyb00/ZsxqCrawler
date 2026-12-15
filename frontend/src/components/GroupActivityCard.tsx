'use client';

/**
 * 群活跃度看板。
 *
 * 所有指标都由本地库统计（`GET /api/groups/{id}/activity`），**不发任何平台请求**，
 * 所以随便切换群与时间窗都不会触发 1059。图表用纯 CSS 柱子画，不引入图表库
 * （项目依赖里没有 recharts/d3，离线打包也不允许随手中新依赖）。
 */

import { useEffect, useState } from 'react';
import { Activity } from 'lucide-react';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { apiClient, Group, GroupActivityResponse } from '@/lib/api';

const DAY_OPTIONS = [7, 30, 90, 365] as const;

const WEEKDAY_LABELS = ['一', '二', '三', '四', '五', '六', '日'];

interface GroupActivityCardProps {
  groups: Group[];
}

function Stat({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div className="rounded-lg border border-gray-200 bg-white px-3 py-2">
      <div className="text-xs text-gray-500">{label}</div>
      <div className="text-lg font-semibold text-gray-900">{value}</div>
      {hint ? <div className="mt-0.5 text-[11px] text-gray-400">{hint}</div> : null}
    </div>
  );
}

export default function GroupActivityCard({ groups }: GroupActivityCardProps) {
  const [groupId, setGroupId] = useState<string>('');
  const [days, setDays] = useState<number>(90);
  const [data, setData] = useState<GroupActivityResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string>('');

  useEffect(() => {
    if (!groupId && groups.length > 0) setGroupId(String(groups[0].group_id));
  }, [groups, groupId]);

  useEffect(() => {
    if (!groupId) return;
    let cancelled = false;
    setLoading(true);
    setError('');
    apiClient
      .getGroupActivity(groupId, days, { timeoutMs: 20_000 })
      .then((result) => {
        if (!cancelled) setData(result);
      })
      .catch((err) => {
        if (!cancelled) {
          setData(null);
          setError(err instanceof Error ? err.message : '读取失败');
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [groupId, days]);

  if (groups.length === 0) {
    return (
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-base">
            <Activity className="h-4 w-4 text-blue-600" />
            群活跃度
          </CardTitle>
          <CardDescription>先采集至少一个社群，这里会按本地数据出图。</CardDescription>
        </CardHeader>
      </Card>
    );
  }

  const summary = data?.summary;
  const monthMax = Math.max(1, ...(data?.by_month.map((item) => item.topics) ?? [1]));
  const weekdayMax = Math.max(1, ...(data?.by_weekday ?? [1]));
  const hourMax = Math.max(1, ...(data?.by_hour ?? [1]));

  return (
    <Card>
      <CardHeader className="flex flex-row flex-wrap items-start justify-between gap-2">
        <div>
          <CardTitle className="flex items-center gap-2 text-base">
            <Activity className="h-4 w-4 text-blue-600" />
            群活跃度
          </CardTitle>
          <CardDescription>
            全部基于本地已采集数据统计，不访问平台；时间窗按话题发布时间计算。
          </CardDescription>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <select
            value={groupId}
            onChange={(event) => setGroupId(event.target.value)}
            className="h-8 rounded-md border border-gray-300 bg-white px-2 text-xs"
          >
            {groups.map((group) => (
              <option key={group.group_id} value={String(group.group_id)}>
                {group.name || group.group_id}
              </option>
            ))}
          </select>
          <div className="flex overflow-hidden rounded-md border border-gray-300">
            {DAY_OPTIONS.map((option) => (
              <button
                key={option}
                type="button"
                onClick={() => setDays(option)}
                className={`px-2 py-1 text-xs ${
                  days === option ? 'bg-blue-600 text-white' : 'bg-white text-gray-600 hover:bg-gray-50'
                }`}
              >
                {option === 365 ? '1 年' : `${option} 天`}
              </button>
            ))}
          </div>
        </div>
      </CardHeader>
      <CardContent className="space-y-4">
        {error ? <p className="text-sm text-red-600">读取失败：{error}</p> : null}
        {loading && !data ? <p className="text-sm text-gray-500">统计中…</p> : null}

        {summary ? (
          <>
            <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
              <Stat label="话题数" value={String(summary.topics)} hint={`评论 ${summary.comments}`} />
              <Stat
                label="活跃日日均"
                value={String(summary.avg_topics_per_day)}
                hint={`${summary.active_days}/${data?.days ?? 0} 天有发布`}
              />
              <Stat
                label="每帖互动"
                value={String(summary.interaction_per_topic)}
                hint="点赞 + 评论 ÷ 话题"
              />
              <Stat
                label="精选占比"
                value={`${Math.round(summary.digest_ratio * 100)}%`}
                hint={`最长连续 ${summary.longest_streak} 天 · 最近 ${summary.current_streak} 天`}
              />
            </div>

            <div>
              <div className="mb-1 flex items-baseline justify-between">
                <span className="text-xs font-medium text-gray-700">月度发布量</span>
                <span className="text-[11px] text-gray-400">
                  峰值 {summary.busiest_day.topics} 帖（{summary.busiest_day.date || '—'}）
                </span>
              </div>
              <div className="flex items-end gap-1">
                {data?.by_month.map((item) => (
                  <div key={item.month} className="flex flex-1 flex-col items-center gap-1">
                    <div
                      className="w-full rounded-t bg-blue-500/80"
                      style={{ height: `${Math.max(4, (item.topics / monthMax) * 72)}px` }}
                      title={`${item.month}：${item.topics} 帖`}
                    />
                    <span className="text-[10px] text-gray-400">{item.month.slice(5)}</span>
                  </div>
                ))}
              </div>
            </div>

            <div className="grid gap-4 sm:grid-cols-2">
              <div>
                <div className="mb-1 text-xs font-medium text-gray-700">按星期分布</div>
                <div className="flex items-end gap-1">
                  {(data?.by_weekday ?? []).map((count, index) => (
                    <div key={WEEKDAY_LABELS[index]} className="flex flex-1 flex-col items-center gap-1">
                      <div
                        className="w-full rounded-t bg-emerald-500/80"
                        style={{ height: `${Math.max(3, (count / weekdayMax) * 56)}px` }}
                        title={`周${WEEKDAY_LABELS[index]}：${count} 帖`}
                      />
                      <span className="text-[10px] text-gray-400">{WEEKDAY_LABELS[index]}</span>
                    </div>
                  ))}
                </div>
              </div>

              <div>
                <div className="mb-1 text-xs font-medium text-gray-700">按小时分布（0–23 点）</div>
                <div className="grid grid-cols-12 gap-0.5">
                  {(data?.by_hour ?? []).map((count, hour) => (
                    <div
                      key={hour}
                      className="h-4 rounded-sm"
                      style={{
                        backgroundColor: count
                          ? `rgba(37, 99, 235, ${(0.15 + (count / hourMax) * 0.85).toFixed(2)})`
                          : '#f3f4f6',
                      }}
                      title={`${hour} 点：${count} 帖`}
                    />
                  ))}
                </div>
                <div className="mt-1 flex justify-between text-[10px] text-gray-400">
                  <span>0 点</span>
                  <span>12 点</span>
                  <span>23 点</span>
                </div>
              </div>
            </div>

            {data.top_authors.length > 0 ? (
              <div>
                <div className="mb-1 text-xs font-medium text-gray-700">核心作者（按发布量）</div>
                <div className="space-y-1">
                  {data.top_authors.map((author) => (
                    <div key={author.user_id} className="flex items-center gap-2 text-xs">
                      <span className="w-28 truncate text-gray-700">{author.name}</span>
                      <div className="h-2 flex-1 overflow-hidden rounded bg-gray-100">
                        <div
                          className="h-full rounded bg-indigo-500/80"
                          style={{ width: `${Math.max(2, author.share * 100)}%` }}
                        />
                      </div>
                      <span className="w-20 text-right text-gray-500">
                        {author.topics} 帖 · {Math.round(author.share * 100)}%
                      </span>
                    </div>
                  ))}
                </div>
              </div>
            ) : null}
          </>
        ) : null}

        {!loading && !error && summary && summary.topics === 0 ? (
          <p className="text-sm text-gray-500">这个时间窗内没有话题，换更长的窗口或先采集。</p>
        ) : null}
      </CardContent>
    </Card>
  );
}