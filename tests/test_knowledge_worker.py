import os
from pathlib import Path
import subprocess
import sys
import json


def test_worker_rejects_mutating_commands_without_loading_heavy_dependencies():
    worker = Path(__file__).resolve().parents[1] / 'src/geo_insight/knowledge/worker.py'
    result = subprocess.run([sys.executable, str(worker)], input='{"operation":"delete","args":[]}\n',
                            capture_output=True, text=True, timeout=10)
    reply = json.loads(result.stdout)
    assert reply['error'] == 'operation_not_allowed'


def test_bilingual_query_recovers_paper_vocabulary():
    from geo_insight.knowledge.geo_kb_adapter import expand_knowledge_query
    assert 'citation precision' in expand_knowledge_query('如何判断引用是否支持企业事实？')
    assert 'repeated' in expand_knowledge_query('如何开展优化前后的重复采样？')


def test_heading_problem_prefers_heading_guidance_over_broad_crawling_terms():
    from geo_insight.knowledge.geo_kb_adapter import primary_knowledge_query
    query, sources = primary_knowledge_query('官网服务页缺少H1对主题识别的影响', 'website_diagnosis')
    assert 'headings' in query
    assert sources == ['G02']
