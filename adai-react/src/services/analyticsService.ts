// src/services/analyticsService.ts

import  api  from '@/lib/api';
import {
  PlacementPerformanceResponse,
  OverviewResponse,
  AiGrowthPredictionResponse,
  AnalyticsTerminalResponse,
} from '@/types/analytics';
import { CampaignPerformanceResponse, ClickDistributionResponse } from '@/types/analytics';
import { ConversionFunnelResponse } from '@/types/analytics';
import { DeviceSplitResponse, EngagementResponse, FraudMonitorResponse } from '@/types/analytics';
import { CTRTrendResponse, ScheduleExportRequest } from '@/types/analytics';
import { TopAd, UserInterestResponse } from '@/types/analytics';
import {
  AnalyticsRange,
  ComparisonResponse,
  ExportParams,
  ScheduleExportResponse,
  FraudBreakdownResponse,
  ModelPerformanceResponse,
  RecommendationPerformanceResponse,
  ShapImportanceResponse,
} from '@/types/analytics';

// Optional period shared by the date-aware endpoints; omitted means "all available data".
const rangeParams = (range?: AnalyticsRange | null) => (range ? { start: range.start, end: range.end } : undefined);

export async function getPlacementPerformance(): Promise<PlacementPerformanceResponse> {
  const response = await api.get<PlacementPerformanceResponse>('/analytics/placement-performance');
  return response.data;
}

export async function getOverview(): Promise<OverviewResponse> {
  const response = await api.get<OverviewResponse>('/analytics/overview');
  return response.data;
}

export async function getAiGrowthPrediction(): Promise<AiGrowthPredictionResponse> {
  const response = await api.get<AiGrowthPredictionResponse>('/analytics/ai-growth');
  return response.data;
}

export async function getTerminalLogs(): Promise<AnalyticsTerminalResponse> {
  const response = await api.get<AnalyticsTerminalResponse>('/analytics/system-terminal');
  return response.data;
}
export async function getCampaignPerformance(range?: AnalyticsRange | null): Promise<CampaignPerformanceResponse> {
  const response = await api.get<CampaignPerformanceResponse>('/analytics/campaign-performance', { params: rangeParams(range) });
  return response.data;
}

export async function getClickDistribution(range?: AnalyticsRange | null): Promise<ClickDistributionResponse> {
  const response = await api.get<ClickDistributionResponse>('/analytics/click-distribution', { params: rangeParams(range) });
  return response.data;
}

export async function getConversionFunnel(range?: AnalyticsRange | null): Promise<ConversionFunnelResponse> {
  const response = await api.get<ConversionFunnelResponse>('/analytics/conversion-funnel', { params: rangeParams(range) });
  return response.data;
}

// Downloads the file built by GET /analytics/export/<kind> for the chosen period and sections.
async function downloadExport(kind: 'csv' | 'excel' | 'pdf', extension: string, params?: ExportParams): Promise<void> {
  const response = await api.get(`/analytics/export/${kind}`, {
    params: { start: params?.start, end: params?.end, sections: params?.sections },
    paramsSerializer: { indexes: null }, // sections=a&sections=b, as FastAPI expects
    responseType: 'blob',
  });
  const label = params?.start && params?.end ? `${params.start}_to_${params.end}` : 'all_time';
  const url = window.URL.createObjectURL(new Blob([response.data]));
  const link = document.createElement('a');
  link.href = url;
  link.download = `analytics_export_${label}.${extension}`;
  link.click();
  window.URL.revokeObjectURL(url);
}

export const exportCSV = (params?: ExportParams): Promise<void> => downloadExport('csv', 'csv', params);

export const exportPDF = (params?: ExportParams): Promise<void> => downloadExport('pdf', 'pdf', params);

export const exportExcel = (params?: ExportParams): Promise<void> => downloadExport('excel', 'xlsx', params);

export async function getComparison(periodA: AnalyticsRange, periodB: AnalyticsRange): Promise<ComparisonResponse> {
  const response = await api.get<ComparisonResponse>('/analytics/compare', {
    params: { start_a: periodA.start, end_a: periodA.end, start_b: periodB.start, end_b: periodB.end },
  });
  return response.data;
}

export async function getDeviceSplit(): Promise<DeviceSplitResponse> {
  const response = await api.get<DeviceSplitResponse>('/analytics/device-split');
  return response.data;
}

export async function getEngagement(range?: AnalyticsRange | null): Promise<EngagementResponse> {
  const response = await api.get<EngagementResponse>('/analytics/engagement', { params: rangeParams(range) });
  return response.data;
}

export async function getFraudMonitor(): Promise<FraudMonitorResponse> {
  const response = await api.get<FraudMonitorResponse>('/analytics/fraud-monitor');
  return response.data;
}

export async function getCtrTrend(): Promise<CTRTrendResponse> {
  const response = await api.get<CTRTrendResponse>('/analytics/ctr-trend');
  return response.data;
}

export async function scheduleAnalyticsExport(payload: ScheduleExportRequest): Promise<ScheduleExportResponse> {
  const response = await api.post<ScheduleExportResponse>('/analytics/export/schedule', payload);
  return response.data;
}

export async function getTopAds(range?: AnalyticsRange | null): Promise<TopAd[]> {
  const response = await api.get<TopAd[]>('/analytics/top-ads', { params: rangeParams(range) });
  return response.data;
}

export async function getUserInterests(): Promise<UserInterestResponse> {
  const response = await api.get<UserInterestResponse>('/analytics/interest-distribution');
  return response.data;
}

export async function getModelPerformance(): Promise<ModelPerformanceResponse> {
  const response = await api.get<ModelPerformanceResponse>('/analytics/model-performance');
  return response.data;
}

export async function getFraudBreakdown(): Promise<FraudBreakdownResponse> {
  const response = await api.get<FraudBreakdownResponse>('/analytics/fraud-breakdown');
  return response.data;
}

export async function getRecommendationPerformance(): Promise<RecommendationPerformanceResponse> {
  const response = await api.get<RecommendationPerformanceResponse>('/analytics/recommendation-performance');
  return response.data;
}

export async function getShapImportance(): Promise<ShapImportanceResponse> {
  const response = await api.get<ShapImportanceResponse>('/analytics/shap-importance');
  return response.data;
}