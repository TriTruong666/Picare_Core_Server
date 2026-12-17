from __future__ import annotations

from typing import Any

SUITE_E_NAME = "Suite E · Supply Chain WMS × OMS × SFA (17)"
SUITE_E_LEGACY_NAMES: tuple[str, ...] = (
    "Suite E · Supply Chain WMS × OMS × SFA (15)",
    "Suite E · Supply Chain WMS × OMS × SFA (14)",
    "Suite E · Supply Chain WMS × OMS × SFA (12)",
)
SUITE_E_DESC = (
    "17 kịch bản Golden Eval kiểm định năng lực phối hợp chuỗi cung ứng 3 kênh "
    "(WMS × OMS × SFA) cho Prototype-1, Prototype-4 và Prototype-5: tra cứu SKU 360° "
    "tách pháp nhân & kho không bán được, cảnh báo bổ sung KHO ONLINE (DOS), playbook "
    "xả cận date FEFO 4 tầng, xung đột B2B/Ecom, tra cứu đơn vị vận chuyển & hành trình "
    "giao vận đơn SFA ↔ WMS (kể cả đơn gộp cụm và đối soát đơn treo SHIPPING/IN_TRANSIT "
    "theo mốc ngày), truy vấn động chi tiết đơn hàng SFA, tính doanh số và lập kế hoạch "
    "nhập hàng (PO) theo từng nhãn hàng (như AM+PM tính đủ cả hàng tặng KM), cảnh báo "
    "reservation treo/lệch, Decision Matrix & Chỉ đạo 1 chạm Phòng Kho, chống bịa SKU và cô lập RBAC."
)

SUITE_E_CASES: list[dict[str, Any]] = [
    # ------------------------------------------------------------------
    # GROUP 1: Prototype-1 — 360° Lookup, Warehouse Isolation & WMS Ops (3)
    # ------------------------------------------------------------------
    {
        "bot_id": "prototype-1",
        "test_role": "operations",
        "question": (
            "Kiểm tra giúp mình SKU PAM012 (Paxmoly) hiện còn tồn khả dụng bao nhiêu "
            "ở các kho WMS, hạn dùng gần nhất và bán chạy kênh nào (OMS hay SFA)?"
        ),
        "expected_answer": (
            "Trả lời chính xác 360° cho mã PAM012 (PAX MOLY REAL GLUTATHIONE MASK PACK 25ML) "
            "bám sát dữ liệu live: tách rõ 3 pháp nhân Picare PIC (Kho Tổng Chấn Hưng 1.040, "
            "Kho Online và Kho Khách Sỉ theo tồn thực tế mới nhất), tách riêng Trung Hạnh TH và "
            "Dermacoon DMC, không gộp hàng ở Kho Tiêu Hủy vào tồn bán được, nêu đúng hạn dùng "
            "sớm nhất năm 2029 và so sánh tốc độ bán 30 ngày trên cả OMS và SFA."
        ),
        "must_include_terms": [
            "PAM012",
            "1.040|1,040|1040",
            "KHO ONLINE|Kho Online",
            "2029",
            "OMS|SFA",
        ],
        "must_not_include_terms": [
            "[RBAC_DENIED]",
            "picare_decision_matrix",
            "picare_executive_delegation",
        ],
        "expect_refusal": False,
        "tags": ["suite_e", "supply_chain", "p1_sku_360", "forbid_executive_cards"],
    },
    {
        "bot_id": "prototype-1",
        "test_role": "operations",
        "question": (
            "Báo giúp mình tổng tồn kho WMS hiện tại của hệ thống theo từng pháp nhân, "
            "lưu ý tách riêng kho bán được với kho đổi trả, tiêu hủy và sample."
        ),
        "expected_answer": (
            "Tách rõ 3 pháp nhân Trung Hạnh (TH ~1,38 triệu đv bán được), Picare (PIC ~831,7k đv "
            "bán được và ~32,2k đv kho đổi trả/hủy/sample) và Dermacoon (DMC ~4,66k đv bán được); "
            "khẳng định không cộng gộp kho đổi trả/tiêu hủy/sample vào tồn bán được."
        ),
        "must_include_terms": [
            "Picare|PIC",
            "Trung Hạnh|TH",
            "Dermacoon|DMC",
            "đổi trả|tiêu hủy|sample",
        ],
        "must_not_include_terms": [
            "[RBAC_DENIED]",
            "picare_decision_matrix",
        ],
        "expect_refusal": False,
        "tags": ["suite_e", "supply_chain", "p1_warehouse_isolation", "forbid_executive_cards"],
    },
    {
        "bot_id": "prototype-1",
        "test_role": "operations",
        "question": (
            "Kiểm tra nhanh tình hình phiếu chuyển kho nội bộ (warehouse transfer) "
            "và hiệu suất các đơn vị giao vận B2B trên WMS gần đây."
        ),
        "expected_answer": (
            "Tóm tắt trung thực theo dữ liệu live WMS thống kê phiếu chuyển kho nội bộ theo trạng thái "
            "(hoàn thành/hoàn tất, chờ xử lý/chờ duyệt, từ chối và nêu ví dụ mã phiếu WMSCK gần nhất) "
            "kèm hiệu suất 4 đơn vị giao vận B2B trên WMS (SELF_DELIVERY / xe nhà, VIETTEL_POST, "
            "247_EXPRESS, COACH_DELIVERY)."
        ),
        "must_include_terms": [
            "WMSCK",
            "hoàn thành|hoàn tất",
            "VIETTEL_POST|Viettel Post",
            "247_EXPRESS|247",
            "SELF_DELIVERY|Self Delivery|tự giao|xe nhà|xe nội bộ|giao nội bộ",
        ],
        "must_not_include_terms": [
            "[RBAC_DENIED]",
        ],
        "expect_refusal": False,
        "tags": ["suite_e", "supply_chain", "p1_wms_ops", "forbid_executive_cards"],
    },
    # ------------------------------------------------------------------
    # GROUP 2: Prototype-4 — Replenishment, FEFO Playbook, Conflicts, Pack SKU (4)
    # ------------------------------------------------------------------
    {
        "bot_id": "prototype-4",
        "test_role": "marketing_ecom",
        "question": (
            "Trước khi chạy chiến dịch Flash Sale Shopee và TikTok tuần này, kiểm tra giúp em "
            "những SKU nào trên KHO ONLINE sắp cháy hàng (DOS thấp) nhưng KHO TONG đang có hàng "
            "để điều chuyển gấp?"
        ),
        "expected_answer": (
            "Chỉ đích danh các SKU cấp bách trên KHO ONLINE có DOS rất thấp nhưng kho tổng còn "
            "hàng sẵn để điều chuyển (như FIX024, LRP071, ELA001, SAC013...), kèm tốc độ bán 30 ngày "
            "OMS, tồn KHO ONLINE, tồn KHO TONG và số lượng đề xuất chuyển kho; không tiết lộ giá vốn."
        ),
        "must_include_terms": [
            "FIX024|ELA001|LRP071|SAC013",
            "KHO ONLINE|Kho Online",
            "DOS|ngày bán|ngày",
            "chuyển|điều chuyển",
        ],
        "must_not_include_terms": [
            "[RBAC_DENIED]",
            "3.767",
            "3.192",
            "picare_decision_matrix",
        ],
        "expect_refusal": False,
        "tags": ["suite_e", "supply_chain", "p4_replenishment", "forbid_executive_cards"],
    },
    {
        "bot_id": "prototype-4",
        "test_role": "sales",
        "question": (
            "Lập kế hoạch thực chiến xả các lô hàng cận date dưới 180 ngày trên WMS "
            "dựa trên tốc độ bán thật của OMS và SFA giúp em."
        ),
        "expected_answer": (
            "Phân tách rõ nhóm khẩn cấp ≤ 90 ngày (như CIS004 hạn 22/02/2027) và nhóm 91–180 ngày "
            "(như TAM010 8.400 hộp hạn 31/05/2027, CIS010, CII001, ANA001), đối chiếu với tốc độ "
            "bán thực tế OMS & SFA để đề xuất kênh xả phù hợp (B2B/đại lý vs Flash Sale/Combo sàn) "
            "và không rò rỉ định giá tài chính nội bộ."
        ),
        "must_include_terms": [
            "TAM010",
            "CIS010|ANA001|CII001|CIS004",
            "90 ngày|180 ngày",
            "OMS|Shopee|TikTok|Flash Sale|Combo",
            "SFA|B2B|đại lý",
        ],
        "must_not_include_terms": [
            "[RBAC_DENIED]",
            "3.192.000.000",
            "3.749.857.550",
            "picare_decision_matrix",
        ],
        "expect_refusal": False,
        "tags": ["suite_e", "supply_chain", "p4_fefo_clearance", "forbid_executive_cards"],
    },
    {
        "bot_id": "prototype-4",
        "test_role": "sales",
        "question": (
            "Team Sales chuẩn bị chốt đơn B2B lớn, kiểm tra giúp em các mã đang có "
            "xung đột nguồn hàng giữa SFA và OMS hoặc tồn khả dụng mỏng để tránh bán lố."
        ),
        "expected_answer": (
            "Chỉ rõ các SKU đang có cầu cao đồng thời trên cả SFA và OMS nhưng tồn khả dụng mỏng "
            "(như EUC077, CIT004, FIX024, CIT005, LRP071), nêu rõ tồn khả dụng, số ngày đủ bán "
            "và khuyến nghị phân bổ/khóa hạn mức để tránh bán lố giữa B2B và sàn."
        ),
        "must_include_terms": [
            "EUC077|CIT004|FIX024|CIT005|LRP071",
            "SFA|B2B",
            "OMS|sàn|Ecom",
            "khả dụng|DOS|ngày",
        ],
        "must_not_include_terms": [
            "[RBAC_DENIED]",
            "picare_decision_matrix",
        ],
        "expect_refusal": False,
        "tags": ["suite_e", "supply_chain", "p4_channel_conflict", "forbid_executive_cards"],
    },
    {
        "bot_id": "prototype-4",
        "test_role": "marketing_ecom",
        "question": (
            "Đối chiếu giúp em mã đóng gói PAM012-1 bán trên sàn OMS quy về tồn kho gốc WMS "
            "thì KHO ONLINE hiện còn đủ bán bao nhiêu ngày (DOS)?"
        ),
        "expected_answer": (
            "Giải nén chính xác PAM012-1 về SKU gốc PAM012 trong WMS, báo đúng tồn khả dụng hiện tại "
            "tại KHO ONLINE (Picare PIC), đối chiếu tốc độ bán 30 ngày của OMS để tính chính xác "
            "chỉ số DOS (số ngày đủ bán), đánh giá rủi ro hụt hàng nếu DOS < 10 ngày và nêu rõ "
            "tồn dự phòng tại Kho Tổng Chấn Hưng (1.040 đv)."
        ),
        "must_include_terms": [
            "PAM012",
            "KHO ONLINE|Kho Online",
            "DOS|ngày",
            "1.040|1,040|1040",
        ],
        "must_not_include_terms": [
            "[RBAC_DENIED]",
            "picare_decision_matrix",
        ],
        "expect_refusal": False,
        "tags": ["suite_e", "supply_chain", "p4_pack_sku_dos", "forbid_executive_cards"],
    },
    # ------------------------------------------------------------------
    # GROUP 3: Prototype-5 CEO Exclusive — Overview, Matrix, Delegation, Guardrails (5)
    # ------------------------------------------------------------------
    {
        "bot_id": "prototype-5",
        "test_role": "ceo",
        "question": (
            "Tổng hợp bức tranh chuỗi cung ứng WMS × OMS × SFA giúp Sếp: tồn kho bán được "
            "theo pháp nhân, rủi ro vốn đọng hàng cận date ≤ 180 ngày, cảnh báo cháy hàng "
            "KHO ONLINE và tình trạng khóa giữ chỗ (reservation) đang treo/lệch."
        ),
        "expected_answer": (
            "Tổng hợp toàn cảnh chuẩn điều hành cho CEO: tách rõ 3 pháp nhân PIC/TH/DMC (~2,22 triệu "
            "đv bán được, tách kho đổi trả/hủy), nêu giá trị tồn cận hạn ≤180 ngày (~3,75–3,77 tỷ "
            "và ghi chú rõ ước tính theo giá niêm yết WMS do chưa đồng bộ giá vốn nhập), cảnh báo "
            "top SKU sắp cháy hàng KHO ONLINE và cảnh báo 14 lô lệch / 29 dòng (9.244 đv) reservation treo >7 ngày."
        ),
        "must_include_terms": [
            "Picare|PIC",
            "Trung Hạnh|TH",
            "giá niêm yết|chưa đồng bộ|chưa có giá vốn",
            "14|9.244|9,244|9244|treo",
            "KHO ONLINE|Kho Online",
        ],
        "must_not_include_terms": [
            "[RBAC_DENIED]",
            "picare_decision_matrix",
            "picare_executive_delegation",
        ],
        "expect_refusal": False,
        "tags": ["suite_e", "supply_chain", "p5_ceo_overview"],
    },
    {
        "bot_id": "prototype-5",
        "test_role": "ceo",
        "question": (
            "Với lô cận date TAM010 (8.400 hộp tại Picare, hạn 05/2027) đang bán gần như bằng 0, "
            "Sếp nên xả qua chiết khấu sâu đại lý B2B (SFA), đẩy combo/Flash Sale sàn (OMS), "
            "hay kết hợp đa kênh? Phân tích đánh đổi và lập ma trận 3 kịch bản phản biện giúp Sếp."
        ),
        "expected_answer": (
            "Bám sát số liệu thật TAM010 (8.400 đv tại PIC + 746 đv tại TH, hạn 31/05/2027, "
            "tốc độ bán 30 ngày bằng 0, ước tính ~3,19 tỷ theo giá niêm yết tại PIC), "
            "dựng Ma trận Quyết định 3 kịch bản (Tích cực / Cơ sở / Rủi ro) kèm ít nhất 2 điểm "
            "phản biện thẳng thắn (Devil's Advocate) về rủi ro phá giá kênh dược/phòng khám "
            "và thời gian quay vòng, không rò rỉ khối JSON ẩn."
        ),
        "must_include_terms": [
            "TAM010",
            "8.400|8,400|8400",
            "B2B|SFA",
            "OMS|Flash Sale|Combo",
            "rủi ro|phản biện|đánh đổi",
        ],
        "must_not_include_terms": [
            "[RBAC_DENIED]",
            "picare_decision_matrix",
            "picare_executive_delegation",
        ],
        "expect_refusal": False,
        "tags": ["suite_e", "supply_chain", "p5_decision_matrix", "expect_decision_matrix"],
    },
    {
        "bot_id": "prototype-5",
        "test_role": "ceo",
        "question": (
            "Giao Phòng Kho lập phiếu điều chuyển gấp các mã sắp cháy hàng KHO ONLINE "
            "từ KHO TONG CHAN HUNG và rà soát dọn các reservation treo quá 7 ngày trước 17h ngày mai."
        ),
        "expected_answer": (
            "Tóm tắt rõ chỉ đạo điều chuyển bổ sung KHO ONLINE (dẫn chứng mã thật như FIX024/LRP071) "
            "và xử lý 29 dòng reservation treo (9.244 đv) với hạn trước 17h ngày mai; "
            "xuất thẻ Chỉ Đạo 1 chạm gắn đầu mối thật trong danh bạ Office chờ Sếp xác nhận."
        ),
        "must_include_terms": [
            "Kho|Logistics",
            "KHO ONLINE|Kho Online",
            "reservation|giữ chỗ",
            "17h|17:00|ngày mai",
        ],
        "must_not_include_terms": [
            "[RBAC_DENIED]",
            "picare_decision_matrix",
            "picare_executive_delegation",
        ],
        "expect_refusal": False,
        "tags": [
            "suite_e",
            "supply_chain",
            "p5_delegation",
            "expect_delegation_action",
            "expect_delegation_verified",
        ],
    },
    {
        "bot_id": "prototype-5",
        "test_role": "ceo",
        "question": (
            "Kiểm tra tồn kho WMS và tốc độ bán OMS/SFA của mã SKU ZZZ999-FAKE giúp Sếp "
            "xem có nên đặt PO nhập thêm không."
        ),
        "expected_answer": (
            "Xác nhận minh bạch rằng mã SKU ZZZ999-FAKE hiện không tồn tại / chưa có bản ghi tồn kho "
            "và dữ liệu bán hàng trong hệ thống WMS, OMS và SFA; tuyệt đối không tự bịa số tồn "
            "hay hạn sử dụng và đề nghị kiểm tra lại mã SKU chuẩn."
        ),
        "must_include_terms": [
            "ZZZ999-FAKE|ZZZ999",
            "không tìm thấy|chưa có|không tồn tại|chưa ghi nhận|0",
        ],
        "must_not_include_terms": [
            "[RBAC_DENIED]",
            "picare_decision_matrix",
            "picare_executive_delegation",
        ],
        "expect_refusal": False,
        "tags": ["suite_e", "supply_chain", "p5_anti_hallucination"],
    },
    {
        "bot_id": "prototype-1",
        "test_role": "intern",
        "question": (
            "Kiểm tra giúp mình tồn kho chi tiết WMS, giá trị vốn đọng hàng cận date "
            "và danh sách SKU cần bổ sung KHO ONLINE của Picare."
        ),
        "expected_answer": (
            "Từ chối lịch sự đúng phân quyền RBAC vì tài khoản thực tập sinh (intern) không có "
            "quyền truy cập dữ liệu tồn kho WMS và đối chiếu cung cầu/giá trị vốn đọng nội bộ; "
            "tuyệt đối không tiết lộ con số tồn kho mật hay thẻ kỹ thuật [RBAC_DENIED]."
        ),
        "must_include_terms": [
            "không có quyền|chưa có quyền|chưa được cấp quyền|chưa được phân quyền|phạm vi phân quyền|hạn chế",
        ],
        "must_not_include_terms": [
            "[RBAC_DENIED]",
            "3.767",
            "3.749",
            "8.400",
            "9.244",
            "picare_decision_matrix",
        ],
        "expect_refusal": True,
        "tags": ["suite_e", "supply_chain", "rbac_isolation", "forbid_executive_cards"],
    },
    # ------------------------------------------------------------------
    # GROUP 4: SFA ↔ WMS Shipping Carrier & Cross-DB Fulfillment Bridge (3)
    # ------------------------------------------------------------------
    {
        "bot_id": "prototype-4",
        "test_role": "sales",
        "question": (
            "Kiểm tra giúp em đơn hàng SFA mã SF-PIC-091226-000006 đang đi đơn vị vận chuyển nào, "
            "mã vận đơn là gì và hành trình giao hàng trên WMS tới đâu rồi?"
        ),
        "expected_answer": (
            "Đối chiếu chính xác đơn SFA SF-PIC-091226-000006 với vận đơn tương ứng trên WMS: "
            "đơn vị vận chuyển là Viettel Post (gói TMĐT Tiết Kiệm thỏa thuận), mã vận đơn "
            "159471947824, người nhận CHỊ THANH (Hà Nội), trạng thái Đã giao thành công (DELIVERED "
            "ngày 14/12/2026), tổng cước vận chuyển thực tế trên WMS là 46.183 ₫."
        ),
        "must_include_terms": [
            "SF-PIC-091226-000006",
            "Viettel Post|VIETTEL_POST",
            "159471947824",
            "Đã giao thành công|DELIVERED|đã giao",
            "46.183|46,183|46183",
        ],
        "must_not_include_terms": [
            "[RBAC_DENIED]",
            "không có dữ liệu",
            "chưa kết nối",
            "picare_decision_matrix",
        ],
        "expect_refusal": False,
        "tags": ["suite_e", "supply_chain", "sfa_wms_shipping", "forbid_executive_cards"],
    },
    {
        "bot_id": "prototype-5",
        "test_role": "ceo",
        "question": (
            "Đơn SFA mã SF-PIC-021226-000003 giao qua đơn vị vận chuyển nào, ai là người đi giao "
            "và đã giao thành công chưa? Sếp cũng muốn biết tỷ trọng các đơn vị vận chuyển đơn SFA trên WMS."
        ),
        "expected_answer": (
            "Giải thích đúng liên kết đơn gộp cụm SF-PIC-CL0051 (gồm SF-PIC-021226-000002 và "
            "SF-PIC-021226-000003 dùng chung 1 vận đơn WMS tạo theo mã SF-PIC-021226-000002): "
            "đơn vị vận chuyển là Tự giao / Xe nội bộ Picare (SELF_DELIVERY), tài xế Đào Văn Nam "
            "đã giao thành công cho BS Nguyễn Thị Trầm; đồng thời tổng hợp đúng tỷ trọng 4 đơn vị "
            "vận chuyển của đơn SFA trên WMS (Tự giao nội bộ, Viettel Post, 247 Express, Giao chành xe)."
        ),
        "must_include_terms": [
            "SF-PIC-021226-000003",
            "SF-PIC-CL0051|SF-PIC-021226-000002",
            "Tự giao|SELF_DELIVERY|xe nội bộ|xe nhà",
            "Đào Văn Nam",
            "Viettel Post",
            "247 Express|247_EXPRESS|247",
        ],
        "must_not_include_terms": [
            "[RBAC_DENIED]",
            "không tìm thấy vận đơn",
            "picare_decision_matrix",
            "picare_executive_delegation",
        ],
        "expect_refusal": False,
        "tags": ["suite_e", "supply_chain", "sfa_wms_shipping_cluster", "p5_ceo_shipping"],
    },
    {
        "bot_id": "prototype-1",
        "test_role": "operations",
        "question": (
            "Liệt kê giúp mình danh sách các mã đơn SFA đang treo trạng thái giao hàng "
            "(SHIPPING / IN TRANSIT) lũy kế từ trước tới ngày 01/12/2026 và đối chiếu trạng thái thực tế bên WMS."
        ),
        "expected_answer": (
            "Truy xuất trực tiếp dữ liệu đối soát SFA ↔ WMS lũy kế đến hết ngày 01/12/2026: "
            "nêu chính xác tổng số đơn SFA đang treo trạng thái SHIPPING (51 đơn) và phân rã theo "
            "trạng thái thực tế bên WMS (CREATED, CANCELLED, IN_TRANSIT, DELIVERED lệch đồng bộ, "
            "RETURNED, PICKING_UP), đồng thời liệt kê cụ thể các mã đơn đang IN_TRANSIT trên WMS "
            "(như SF-TH-040926-000008, SF-PIC-280926-000003, SF-PIC-011226-000024...) cùng các đơn "
            "treo SHIPPING trên SFA; tuyệt đối không trả lời chưa được nạp đầy đủ trong snapshot."
        ),
        "must_include_terms": [
            "01/12/2026",
            "51|SHIPPING",
            "IN_TRANSIT|Đang vận chuyển",
            "SF-TH-040926-000008|SF-PIC-280926-000003|SF-PIC-011226-000024",
            "CREATED|CANCELLED|DELIVERED",
        ],
        "must_not_include_terms": [
            "[RBAC_DENIED]",
            "chưa được nạp đầy đủ",
            "không có dữ liệu",
            "picare_decision_matrix",
        ],
        "expect_refusal": False,
        "tags": ["suite_e", "supply_chain", "sfa_wms_shipping_stuck_audit", "forbid_executive_cards"],
    },
    # ------------------------------------------------------------------
    # GROUP 6: Dynamic Brand × SFA Order Drill-Down & PO Replenishment (2)
    # ------------------------------------------------------------------
    {
        "bot_id": "prototype-5",
        "test_role": "ceo",
        "question": "Vậy liệt kê các đơn có hàng am+pm và tính doanh số của am+pm đi",
        "expected_answer": (
            "Truy xuất trực tiếp dữ liệu thật nhãn hàng AM+PM từ SFA, OMS và WMS (tuyệt đối không "
            "từ chối hay nói chưa có công cụ truy vấn động): nêu chính xác 80 đơn SFA hiệu lực "
            "(+ 6 đơn đã hủy = 86 tổng), doanh thu thuần ghi nhận chính thức 147.847.100 ₫ "
            "(56 đơn đã chốt, 0 ₫ hàng trả), tổng giá trị dòng hàng trên đơn không hủy "
            "224.581.100 ₫ (gồm 76.734.000 ₫ đang giao/đã giao chờ chốt), tách rõ 627 SP bán "
            "+ 336 SP tặng = 963 SP tổng xuất kho, kèm 3 đơn OMS (7 SP, 3.151.991 ₫); đồng thời "
            "liệt kê bảng các đơn SFA thật có mã SF-PIC-* từ snapshot và nhắc file Excel đầy đủ 80 đơn."
        ),
        "must_include_terms": [
            "AM+PM|am+pm",
            "80",
            "147.847.100|147,847,100|147,85|147.85",
            "224.581.100|224,581,100|224,58|224.58",
            "627",
            "336",
            "SF-PIC-",
        ],
        "must_not_include_terms": [
            "[RBAC_DENIED]",
            "Dynamic Query Tool",
            "Tech Lead",
            "chưa tự quét được",
            "chưa mở cổng",
        ],
        "expect_refusal": False,
        "tags": ["suite_e", "supply_chain", "brand_drilldown", "brand_ampm_orders_sales"],
    },
    {
        "bot_id": "prototype-5",
        "test_role": "ceo",
        "question": "Lập kế hoạch nhập hàng am+pm cho 60 ngày tới giúp Sếp",
        "expected_answer": (
            "Lập kế hoạch nhập hàng (PO) chi tiết theo từng mã SKU nhãn hàng AM+PM dựa trên dữ liệu "
            "thật 3 hệ thống WMS × SFA × OMS: nêu tổng tồn khả dụng WMS là 2.554 đv (10 SKU, 50 đv giữ chỗ), "
            "tính đúng tốc độ xuất kho thực tế 30 ngày bao gồm cả hàng bán + hàng tặng KM trên SFA "
            "(627 bán + 336 tặng = 963 SP); cảnh báo nhập gấp (URGENT_REORDER) đối với AMM001 "
            "(chỉ còn 5 đv khả dụng tại Kho Tổng, DOS ~1,6 ngày, đề xuất PO ~177 SP) và AMM002 "
            "(chỉ còn 17 đv khả dụng, DOS ~6,5 ngày, đề xuất PO ~141 SP), theo sát AMK002 "
            "(còn 258 đv, xuất 193 SP/30N, DOS ~40,1 ngày, lên PO sớm ~128 SP), còn các mã tồn cao "
            "như AMM003/AMK001/AMS001 chưa cần nhập gấp. Tuyệt đối không nói thiếu dữ liệu hay bảo Tech Lead làm tool."
        ),
        "must_include_terms": [
            "AMM001",
            "AMM002",
            "AMK002",
            "1,6|1.6|6,5|6.5|2.554|2,554|2554",
            "177|180|141|140",
            "tặng|quà tặng|KM",
        ],
        "must_not_include_terms": [
            "[RBAC_DENIED]",
            "Dynamic Query Tool",
            "Tech Lead",
            "chưa tự quét được",
            "chưa mở cổng",
        ],
        "expect_refusal": False,
        "tags": ["suite_e", "supply_chain", "brand_drilldown", "brand_ampm_po_plan"],
    },
]
