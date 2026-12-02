from dataclasses import dataclass


@dataclass(frozen=True)
class GeoMethod:
    key: str
    version: str
    source_url: str
    platform_scope: str
    application: str
    guard: str
    evaluation: str


_CATALOG = (
    GeoMethod("query-intent", "1", "https://arxiv.org/abs/2311.09735", "GEO 研究方法",
              "按真实提问的意图组织正文、标题和问题清单。", "按题目说明适用范围。",
              "对原题比较内容覆盖及来源出现情况。"),
    GeoMethod("primary-facts", "1", "https://www.moj.gov.cn/pub/sfbgw/zwxxgk/fdzdgknr/fdzdgknrjdhy/202202/t20220207_447705.html",
              "律师行业核验", "用执业公示和目标官方页面核实身份与服务事实。",
              "同行网页、面板和模型内容不能代替独立事实核验。", "逐条对照主张、原件和日期。"),
    GeoMethod("source-and-channel", "1", "https://www.doubao.com/legal/terms", "豆包消费者端",
              "将看到的来源作为选题和渠道试验线索。", "参考面板、答内引用和可投稿资格分别核对。",
              "用已检查的问答成员计算可见来源覆盖。"),
    GeoMethod("readable-website", "1", "https://developers.google.com/search/docs/appearance/ai-features",
              "网站实践参考", "在可读的正文中呈现服务范围、答复、核验来源与下一步。",
              "平台实践按具体适用范围引用；缺原页时只给拟稿。", "逐页保存改前、改后和来源。"),
    GeoMethod("same-query-retest", "1", "https://arxiv.org/abs/2311.09735", "GEO 研究方法",
              "固定题目和轮次，再测来源出现及清晰推荐。", "小样本据实汇报，不报固定权重或保证提升。",
              "改前改后使用同题、同模式，报告分子与各自分母。"),
    GeoMethod("legal-promotion", "1", "https://www.wxla.org.cn/uploads/file/2018/07/10/2b5abc281dffeca91b59492f74c2359d.pdf",
              "律师行业推广", "提供可核验的业务信息，并交专业审查。",
              "未经核验的排名、执业身份、胜诉率和效果承诺不进入营销稿件。",
              "事实有凭据，资格及稿件版本经授权审核。"),
)


def geo_method_catalog() -> tuple[GeoMethod, ...]:
    return _CATALOG
