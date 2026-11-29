"""LH 지적확정측량 시스템 데이터 모델 및 상수."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

PAN_LIST_VIEW_URL = "https://lcs.lh.or.kr/pan/selectPanListView.do"
PAN_LIST_API_URL = "https://lcs.lh.or.kr/pan/selectPanList.do"
NOTICE_LIST_VIEW_URL = "https://lcs.lh.or.kr/nf/selectOsdAnncFctsList.do"
NOTICE_LIST_API_URL = "https://lcs.lh.or.kr/nf/selectOsdAnncFctsDataList.do"
NOTICE_DETAIL_URL_TEMPLATE = (
    "https://lcs.lh.or.kr/nf/selectNfDetailInfo.do?anncFctsSn={sn}"
)

# 공통코드 LRE_PAN_PGRS_SS_CD (2026-11-29 실측 기준)
PAN_STATUS_NAMES: dict[str, str] = {
    "01": "접수대기중",
    "02": "접수중",
    "03": "접수마감",
    "04": "계량 평가중",
    "05": "예비선정",
    "06": "평정위원 등록",
    "07": "평정위원 심사중",
    "08": "최종선정완료",
    "09": "결과게시",
    "10": "공고계약",
    "11": "공고계약중지 접수중",
    "12": "공고계약중지",
}

# 진행상태 변경 시 알림을 발송할 주요 상태 코드 (내부 심의 중간단계 제외)
NOTIFY_STATUS_CODES: frozenset[str] = frozenset({
    "02",  # 접수중
    "03",  # 접수마감
    "05",  # 예비선정
    "08",  # 최종선정완료
    "09",  # 결과게시
    "11",  # 공고계약중지 접수중
    "12",  # 공고계약중지
})

# 현재 접수 진행 중으로 간주하는 상태 코드
OPEN_STATUS_CODES: frozenset[str] = frozenset({"01", "02"})


def _clean_str(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


@dataclass
class LhPan:
    """LH 지적확정측량 공고 항목."""

    lre_pan_no: str
    pan_nm: str
    pan_st_dt: str = ""
    pan_ed_dt: str = ""
    ara_hdq_nm: str = ""
    dep_nm: str = ""
    rpsb_empnm: str = ""
    status_cd: str = ""
    status_nm: str = ""

    @classmethod
    def from_api(cls, row: dict[str, Any]) -> LhPan:
        """API 응답 resultList 항목을 LhPan으로 변환한다."""
        status_cd = _clean_str(row.get("lrePanPgrsSsCd"))
        status_nm = _clean_str(row.get("lrePanPgrsSsNm")) or PAN_STATUS_NAMES.get(
            status_cd, status_cd
        )
        return cls(
            lre_pan_no=_clean_str(row.get("lrePanNo")),
            pan_nm=_clean_str(row.get("panNm")),
            pan_st_dt=_clean_str(row.get("panStDt")),
            pan_ed_dt=_clean_str(row.get("panEdDt")),
            ara_hdq_nm=_clean_str(row.get("araHdqNm")),
            dep_nm=_clean_str(row.get("depNm")),
            rpsb_empnm=_clean_str(row.get("rpsbEmpnm")),
            status_cd=status_cd,
            status_nm=status_nm,
        )

    def to_dict(self) -> dict[str, str]:
        return {
            "lrePanNo": self.lre_pan_no,
            "panNm": self.pan_nm,
            "panStDt": self.pan_st_dt,
            "panEdDt": self.pan_ed_dt,
            "araHdqNm": self.ara_hdq_nm,
            "depNm": self.dep_nm,
            "rpsbEmpnm": self.rpsb_empnm,
            "lrePanPgrsSsCd": self.status_cd,
            "lrePanPgrsSsNm": self.status_nm,
        }


@dataclass
class LhNotice:
    """LH 지적확정측량 공지사항 항목."""

    annc_fcts_sn: str
    annc_fcts_tl: str
    annc_fcts_cts: str = ""
    annc_upd_dttm: str = ""

    @classmethod
    def from_api(cls, row: dict[str, Any]) -> LhNotice:
        """API 응답 resultList 항목을 LhNotice로 변환한다."""
        return cls(
            annc_fcts_sn=_clean_str(row.get("anncFctsSn")),
            annc_fcts_tl=_clean_str(row.get("anncFctsTl")),
            annc_fcts_cts=_clean_str(row.get("anncFctsCts")),
            annc_upd_dttm=_clean_str(row.get("anncUpdDttm")),
        )

    @property
    def detail_url(self) -> str:
        return NOTICE_DETAIL_URL_TEMPLATE.format(sn=self.annc_fcts_sn)

    def to_dict(self) -> dict[str, str]:
        return {
            "anncFctsSn": self.annc_fcts_sn,
            "anncFctsTl": self.annc_fcts_tl,
            "anncFctsCts": self.annc_fcts_cts,
            "anncUpdDttm": self.annc_upd_dttm,
        }
