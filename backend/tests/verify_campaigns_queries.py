import asyncio, random, json
from datetime import datetime, timedelta, timezone
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from sqlalchemy import insert, text
from app.db.models import Base, AdCampaign, AdCreative, ClickEvent, FraudEvent, MLPredictionLog, ShapInsight
from app.services.campaigns_service import CampaignsService

random.seed(1)
URL="postgresql+asyncpg://postgres:pw@localhost:5432/adtest"

async def main():
    eng=create_async_engine(URL)
    async with eng.begin() as c:
        T=[m.__table__ for m in (AdCampaign,AdCreative,ClickEvent,FraudEvent,MLPredictionLog,ShapInsight)]
        await c.run_sync(lambda sc: Base.metadata.drop_all(sc,tables=T))
        await c.run_sync(lambda sc: Base.metadata.create_all(sc,tables=T))
    S=async_sessionmaker(eng,expire_on_commit=False)
    now=datetime.now(timezone.utc)
    async with S() as s:
        # campaigns
        for i,(n,sp,rv) in enumerate([("Alpha",1000,3000),("Beta",2000,1000),("Gamma",500,0)],1):
            await s.execute(insert(AdCampaign).values(campaign_id=i,advertiser_id="a",campaign_name=n,budget=5000,spend=sp,revenue=rv,status="active"))
        await s.execute(insert(AdCreative),[
          dict(ad_id=1,campaign_id=1,format="Video",category="Sports",status="active"),
          dict(ad_id=2,campaign_id=1,format="Native",category="Gaming",status="active"),
          dict(ad_id=3,campaign_id=2,format="Banner",category="Tech",status="active"),
          dict(ad_id=4,campaign_id=3,format="Banner",category="Auto",status="active")])
        users=[f"u{i}" for i in range(40)]
        fraud_users=set(users[:4])
        clicks=[];preds=[];shaps=[]
        ad_camp={"ad_001":1,"ad_002":1,"ad_003":2,"ad_004":3}
        for k in range(1500):
            ad=random.choice(list(ad_camp)); cid=ad_camp[ad]; u=random.choice(users)
            clicked = random.random()<0.12
            ts=now-timedelta(seconds=random.randint(0,600))
            p=random.uniform(0.01,0.2); fr=random.uniform(0.8,0.99) if u in fraud_users else random.uniform(0,0.3)
            clicks.append(dict(timestamp=ts,user_id=u,ad_id=ad,campaign_id=cid,clicked=clicked,predicted_ctr=p,actual_outcome=int(clicked),location="IN"))
            preds.append(dict(event_id=f"e{k}",timestamp=ts,user_id=u,ad_id=ad,campaign_id=cid,click_probability=p,fraud_probability=fr,recommendation_score=random.random(),model_version="t",inference_latency_ms=random.uniform(5,40)))
        # one tiny ad: 1 impression 1 click -> must not win
        clicks.append(dict(timestamp=now,user_id="u30",ad_id="ad_004",campaign_id=3,clicked=False,predicted_ctr=.1,actual_outcome=0,location="IN"))
        clicks.append(dict(timestamp=now,user_id="u30",ad_id="ad_004",campaign_id=3,clicked=True,predicted_ctr=.1,actual_outcome=1,location="IN"))
        await s.execute(insert(ClickEvent),clicks)
        await s.execute(insert(MLPredictionLog),preds)
        await s.execute(insert(FraudEvent),[dict(timestamp=now,user_id=u,ip_address="1.1.1.1",fraud_score=0.95,fraud_category="Bot Farm",status="Blocked",severity="CRITICAL") for u in fraud_users])
        await s.commit()
        pid=(await s.execute(text("select prediction_id, campaign_id from ml_prediction_logs limit 200"))).all()
        rows=[]
        for pr,cid in pid:
            for f in ["device_type","hour","age","historical_ctr"]:
                rows.append(dict(campaign_id=cid,prediction_id=pr,feature_name=f,shap_value=random.uniform(-.5,.5),predicted_ctr=.1,created_at=now))
        rows.append(dict(campaign_id=1,prediction_id=None,feature_name="seedfeat",shap_value=1.0,predicted_ctr=.05,auc_score=.9,created_at=now))
        await s.execute(insert(ShapInsight),rows); await s.commit()

    async with S() as s:
        svc=CampaignsService(db=s)
        print("== INTEL"); 
        for c in (await svc.get_campaign_intelligence()).campaigns: print(c.model_dump())
        print("== TOP ADS")
        for a in await svc.get_top_ads(): print(a.model_dump())
        print("== SHAP")
        for x in await svc.get_shap_insights(): print(x.campaign_id,x.source,x.predicted_ctr,x.auc_score,[(f.feature,f.shap_value) for f in x.features])
        print("== INSIGHTS")
        print(json.dumps((await svc.get_campaign_model_insights()).model_dump(mode="json"),indent=1)[:1800])
        # fallback: delete live shap rows -> seed
        await s.execute(text("delete from shap_insights where prediction_id is not null")); await s.commit()
        print("== SHAP fallback")
        for x in await svc.get_shap_insights(): print(x.campaign_id,x.source,x.auc_score)
        # empty-window case
        await s.execute(text("delete from ml_prediction_logs")); await s.commit()
        ins=await svc.get_campaign_model_insights(); print("== EMPTY", ins.ctr_model.status, ins.campaigns)
asyncio.run(main())