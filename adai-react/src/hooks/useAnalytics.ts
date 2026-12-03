// src/hooks/useAnalytics.ts
//
// Single source of truth for the Analytics page. Call it ONCE (in pages/Analytics.jsx) and pass
// the slices down as props: one REST load for the first paint, then one WebSocket that keeps
// every section live.

import { useState, useEffect, useCallback, useRef } from 'react';
import {
    getPlacementPerformance,
    getOverview,
    getAiGrowthPrediction,
    getTerminalLogs,
    getCampaignPerformance,
    getClickDistribution,
    getConversionFunnel,
    getDeviceSplit,
    getEngagement,
    getFraudMonitor,
    getCtrTrend,
    getTopAds,
    getUserInterests,
    getModelPerformance,
    getFraudBreakdown,
    getRecommendationPerformance,
    getShapImportance,
} from '@/services/analyticsService';
import { useAnalyticsWebSocket } from '@/hooks/useAnalyticsWebSocket';
import {
    AIAdDecisionResponse,
    AiGrowthPredictionResponse,
    AnalyticsLiveSnapshot,
    AnalyticsRange,
    CampaignOpportunityRadarResponse,
    CampaignPerformanceItem,
    ClickDistributionChannel,
    ConversionFunnelResponse,
    CTRTrendResponse,
    DeviceItem,
    EngagementResponse,
    FraudBreakdownResponse,
    FraudMonitorResponse,
    ModelIntelligenceResponse,
    ModelPerformanceResponse,
    OverviewResponse,
    PlacementPerformanceItem,
    RecommendationPerformanceResponse,
    ShapImportanceResponse,
    TerminalLog,
    TopAd,
    UserInterest,
} from '@/types/analytics';

const DEFAULT_OVERVIEW: OverviewResponse = {
    active_users: 0,
    events_per_second: 0,
    avg_bid_latency: 0,
    fraud_rate: 0,
    previous_active_users: 0,
    previous_events_per_second: 0,
    previous_avg_bid_latency: 0,
    previous_fraud_rate: 0,
};

const DEFAULT_CONVERSION_FUNNEL: ConversionFunnelResponse = {
    impressions: 0,
    clicks: 0,
    conversions: 0,
    revenue_events: 0,
    click_rate: 0,
    conversion_rate: 0,
    revenue_rate: 0,
    impression_drop: 0,
    click_drop: 0,
    conversion_drop: 0,
};

const DEFAULT_ENGAGEMENT: EngagementResponse = {
    average_session_duration: 0,
    bounce_rate: 0,
    returning_users: 0,
    engagement_score: 0,
};

const DEFAULT_FRAUD_MONITOR: FraudMonitorResponse = {
    blocked_today: 0,
    flagged: 0,
    clean: 0,
    events: [],
};

const DEFAULT_AI_GROWTH: AiGrowthPredictionResponse = {
    prediction_accuracy: 0,
    recommendation_score: 0,
    fraud_probability: 0,
    click_probability: 0,
    growth_forecast: 0,
    confidence: 0,
    model_version: '',
};

const DEFAULT_CTR_TREND: CTRTrendResponse = {
    current_ctr: 0,
    target_ctr: 5.0,
    points: [],
};

const LOAD_ERROR_MESSAGE = 'Failed to load analytics data.';

// The backend returns the device split as { desktop, mobile, tablet }; the panel renders a list.
type RawDeviceSplit = { devices?: DeviceItem[]; desktop?: number; mobile?: number; tablet?: number };

function normalizeDeviceSplit(raw: RawDeviceSplit): { devices: DeviceItem[] } {
    if (Array.isArray(raw.devices)) return { devices: raw.devices };
    const shares: Array<[string, number | undefined]> = [
        ['Desktop', raw.desktop],
        ['Mobile', raw.mobile],
        ['Tablet', raw.tablet],
    ];
    return {
        devices: shares.map(([deviceType, share]) => ({
            device_type: deviceType,
            percentage: Number(share ?? 0),
            trend: 'neutral' as const,
            trend_value: '',
        })),
    };
}

export interface UseAnalyticsReturn {
    placementPerformance: { placements: PlacementPerformanceItem[] };
    overview: OverviewResponse;
    aiGrowthPrediction: AiGrowthPredictionResponse;
    campaignPerformance: { campaigns: CampaignPerformanceItem[] };
    clickDistribution: { total_clicks: number; channels: ClickDistributionChannel[] };
    conversionFunnel: ConversionFunnelResponse;
    deviceSplit: { devices: DeviceItem[] };
    engagement: EngagementResponse;
    fraudMonitor: FraudMonitorResponse;
    ctrTrend: CTRTrendResponse;
    topAds: TopAd[];
    userInterests: UserInterest[];
    terminalLogs: TerminalLog[];
    modelPerformance: ModelPerformanceResponse | null;
    fraudBreakdown: FraudBreakdownResponse | null;
    recommendationPerformance: RecommendationPerformanceResponse | null;
    shapImportance: ShapImportanceResponse | null;
    modelIntelligence: ModelIntelligenceResponse | null;
    aiAdDecision: AIAdDecisionResponse | null;
    campaignOpportunities: CampaignOpportunityRadarResponse | null;
    loading: boolean;
    error: string | null;
    isConnected: boolean;
    refetch: () => void;
}

export function useAnalytics(range?: AnalyticsRange | null): UseAnalyticsReturn {
    const rangeStart = range?.start;
    const rangeEnd = range?.end;
    const [placementPerformance, setPlacementPerformance] = useState<{ placements: PlacementPerformanceItem[] }>({ placements: [] });
    const [overview, setOverview] = useState<OverviewResponse>(DEFAULT_OVERVIEW);
    const [aiGrowthPrediction, setAiGrowthPrediction] = useState<AiGrowthPredictionResponse>(DEFAULT_AI_GROWTH);
    const [conversionFunnel, setConversionFunnel] = useState<ConversionFunnelResponse>(DEFAULT_CONVERSION_FUNNEL);
    const [deviceSplit, setDeviceSplit] = useState<{ devices: DeviceItem[] }>({ devices: [] });
    const [engagement, setEngagement] = useState<EngagementResponse>(DEFAULT_ENGAGEMENT);
    const [fraudMonitor, setFraudMonitor] = useState<FraudMonitorResponse>(DEFAULT_FRAUD_MONITOR);
    const [ctrTrend, setCtrTrend] = useState<CTRTrendResponse>(DEFAULT_CTR_TREND);
    const [topAds, setTopAds] = useState<TopAd[]>([]);
    const [userInterests, setUserInterests] = useState<UserInterest[]>([]);
    const [terminalLogs, setTerminalLogs] = useState<TerminalLog[]>([]);
    const [modelPerformance, setModelPerformance] = useState<ModelPerformanceResponse | null>(null);
    const [fraudBreakdown, setFraudBreakdown] = useState<FraudBreakdownResponse | null>(null);
    const [recommendationPerformance, setRecommendationPerformance] = useState<RecommendationPerformanceResponse | null>(null);
    const [shapImportance, setShapImportance] = useState<ShapImportanceResponse | null>(null);
    const [modelIntelligence, setModelIntelligence] = useState<ModelIntelligenceResponse | null>(null);
    const [aiAdDecision, setAiAdDecision] = useState<AIAdDecisionResponse | null>(null);
    const [campaignOpportunities, setCampaignOpportunities] = useState<CampaignOpportunityRadarResponse | null>(null);
    const [campaignPerformance, setCampaignPerformance] = useState<{ campaigns: CampaignPerformanceItem[] }>({ campaigns: [] });
    const [clickDistribution, setClickDistribution] = useState<{ total_clicks: number; channels: ClickDistributionChannel[] }>({
        total_clicks: 0,
        channels: [],
    });

    const [loading, setLoading] = useState<boolean>(true);
    const [error, setError] = useState<string | null>(null);

    // Once a live snapshot has arrived it is newer than anything the initial REST load returns.
    const snapshotSeenRef = useRef(false);

    const applySnapshot = useCallback((snapshot: AnalyticsLiveSnapshot) => {
        snapshotSeenRef.current = true;

        if (snapshot.overview) setOverview(snapshot.overview);
        if (snapshot.ctr_trend) setCtrTrend(snapshot.ctr_trend);
        if (snapshot.click_distribution) setClickDistribution(snapshot.click_distribution);
        if (snapshot.engagement) setEngagement(snapshot.engagement);
        if (snapshot.device_split) setDeviceSplit(normalizeDeviceSplit(snapshot.device_split as RawDeviceSplit));
        if (snapshot.top_ads) setTopAds(snapshot.top_ads);
        if (snapshot.ai_growth) setAiGrowthPrediction(snapshot.ai_growth);
        if (snapshot.user_interests) setUserInterests(snapshot.user_interests.interests);
        if (snapshot.conversion_funnel) setConversionFunnel(snapshot.conversion_funnel);
        if (snapshot.placement_performance) setPlacementPerformance(snapshot.placement_performance);
        if (snapshot.fraud_monitor) setFraudMonitor(snapshot.fraud_monitor);
        if (snapshot.campaign_performance) setCampaignPerformance(snapshot.campaign_performance);
        if (snapshot.terminal_logs) setTerminalLogs(snapshot.terminal_logs.logs);
        if (snapshot.model_performance) setModelPerformance(snapshot.model_performance);
        if (snapshot.fraud_breakdown) setFraudBreakdown(snapshot.fraud_breakdown);
        if (snapshot.recommendation_performance) setRecommendationPerformance(snapshot.recommendation_performance);
        if (snapshot.shap_importance) setShapImportance(snapshot.shap_importance);
        if (snapshot.model_intelligence) setModelIntelligence(snapshot.model_intelligence);
        if (snapshot.ai_ad_decision) setAiAdDecision(snapshot.ai_ad_decision);
        if (snapshot.campaign_opportunities) setCampaignOpportunities(snapshot.campaign_opportunities);

        setLoading(false);
        setError(null);
    }, []);

    const isConnected = useAnalyticsWebSocket(applySnapshot, range);

    const fetchData = useCallback(async () => {
        setError(null);
        const period = rangeStart && rangeEnd ? { start: rangeStart, end: rangeEnd } : null;

        try {
            const results = await Promise.allSettled([
                getPlacementPerformance(),
                getOverview(),
                getAiGrowthPrediction(),
                getTerminalLogs(),
                getCampaignPerformance(period),
                getClickDistribution(period),
                getConversionFunnel(period),
                getDeviceSplit(),
                getEngagement(period),
                getFraudMonitor(),
                getCtrTrend(),
                getTopAds(period),
                getUserInterests(),
                getModelPerformance(),
                getFraudBreakdown(),
                getRecommendationPerformance(),
                getShapImportance(),
            ]);

            if (snapshotSeenRef.current) return;

            const [
                placementResult,
                overviewResult,
                aiGrowthResult,
                terminalResult,
                campaignResult,
                clickResult,
                funnelResult,
                deviceResult,
                engagementResult,
                fraudResult,
                ctrResult,
                topAdsResult,
                interestsResult,
                modelPerformanceResult,
                fraudBreakdownResult,
                recommendationResult,
                shapResult,
            ] = results;

            if (placementResult.status === 'fulfilled') setPlacementPerformance(placementResult.value);
            if (overviewResult.status === 'fulfilled') setOverview(overviewResult.value);
            if (aiGrowthResult.status === 'fulfilled') setAiGrowthPrediction(aiGrowthResult.value);
            if (terminalResult.status === 'fulfilled') setTerminalLogs(terminalResult.value.logs);
            if (campaignResult.status === 'fulfilled') setCampaignPerformance(campaignResult.value);
            if (clickResult.status === 'fulfilled') setClickDistribution(clickResult.value);
            if (funnelResult.status === 'fulfilled') setConversionFunnel(funnelResult.value);
            if (deviceResult.status === 'fulfilled') setDeviceSplit(normalizeDeviceSplit(deviceResult.value as RawDeviceSplit));
            if (engagementResult.status === 'fulfilled') setEngagement(engagementResult.value);
            if (fraudResult.status === 'fulfilled') setFraudMonitor(fraudResult.value);
            if (ctrResult.status === 'fulfilled') setCtrTrend(ctrResult.value);
            if (topAdsResult.status === 'fulfilled') setTopAds(topAdsResult.value);
            if (interestsResult.status === 'fulfilled') setUserInterests(interestsResult.value.interests);
            if (modelPerformanceResult.status === 'fulfilled') setModelPerformance(modelPerformanceResult.value);
            if (fraudBreakdownResult.status === 'fulfilled') setFraudBreakdown(fraudBreakdownResult.value);
            if (recommendationResult.status === 'fulfilled') setRecommendationPerformance(recommendationResult.value);
            if (shapResult.status === 'fulfilled') setShapImportance(shapResult.value);

            if (results.some((result) => result.status === 'rejected')) {
                setError(LOAD_ERROR_MESSAGE);
            }
        } catch {
            if (!snapshotSeenRef.current) setError(LOAD_ERROR_MESSAGE);
        } finally {
            setLoading(false);
        }
    }, [rangeStart, rangeEnd]);

    useEffect(() => {
        // A new period: let this load apply until the new socket delivers its first snapshot.
        snapshotSeenRef.current = false;
        fetchData();
    }, [fetchData]);

    return {
        placementPerformance,
        overview,
        aiGrowthPrediction,
        campaignPerformance,
        clickDistribution,
        conversionFunnel,
        deviceSplit,
        engagement,
        fraudMonitor,
        ctrTrend,
        topAds,
        userInterests,
        terminalLogs,
        modelPerformance,
        fraudBreakdown,
        recommendationPerformance,
        shapImportance,
        modelIntelligence,
        aiAdDecision,
        campaignOpportunities,
        loading,
        error,
        isConnected,
        refetch: fetchData,
    };
}