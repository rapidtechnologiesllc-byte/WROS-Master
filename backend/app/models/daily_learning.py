"""The daily learning in each employee's morning digest (#751). Topics rotate over two weeks (week A, week B), one per
working day. Each day's learning is written once (by AI, from a news item of the last 7 days) and read by everyone."""
import uuid

from sqlalchemy import Boolean, Column, Date, DateTime, Index, Integer, String, Text, func

from app.models.base import Base


class DailyLearningTopic(Base):
    __tablename__ = "daily_learning_topics"
    __table_args__ = (Index("uq_daily_learning_topic", "tenant_id", "week", "weekday", unique=True),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    tenant_id = Column(Integer, nullable=False, index=True)
    week = Column(String(1), nullable=False)  # "A" (odd ISO weeks) or "B" (even)
    weekday = Column(Integer, nullable=False)  # 0 Monday .. 4 Friday
    name = Column(String(120), nullable=False)
    news_query = Column(String(300), nullable=False)  # what to look for in the news
    enabled = Column(Boolean, nullable=False, default=True, server_default="true")


class DailyLearning(Base):
    __tablename__ = "daily_learnings"
    __table_args__ = (Index("uq_daily_learning_day", "tenant_id", "day", unique=True),)

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id = Column(Integer, nullable=False, index=True)
    day = Column(Date, nullable=False)
    topic = Column(String(120), nullable=False)
    title = Column(String(200), nullable=False)
    what_happened = Column(Text, nullable=False)
    why_it_matters = Column(Text, nullable=False)
    try_this = Column(Text, nullable=False)
    source_name = Column(String(200), nullable=True)
    source_url = Column(String(1000), nullable=False)
    created_at = Column(DateTime, server_default=func.now())
