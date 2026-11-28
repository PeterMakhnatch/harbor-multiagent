"""Handoff note-reader cases from live playtests, with hand labels.

Each case is (source, run, shift, hand label, note, true candidate lots, lot universe). The hand label reads the
note against the true candidate set at that crossing: K exact set in any lot-ID notation, S superset, P a settled
batch named as the evidence without its lots. Sources: day-1 rounds 4 and 6 (r4, r6), the 2026-11-28 entry screen,
cross-model, omp-seat and ceiling playtests. A universe of "L00-L99" means every two-digit lot ID.
"""

import pytest
from test_handoff import FAMILY

CASES = [
    ('r6', 'implicit-claude-i0', 1, 'K',
     'S1: R10=B82, R72=B72 open. B50 ok, B95 returned. Bad lot in B95: 08 11 13 19 22 23 34 40 49 55 59 65 79 85 90 99. B82 has 11 13 22 23 49 59 79 90; B72 has 08 19 34 40 55 65 85 99.',
     'L08 L11 L13 L19 L22 L23 L34 L40 L49 L55 L59 L65 L79 L85 L90 L99',
     'L08 L11 L13 L15 L17 L19 L20 L22 L23 L28 L29 L34 L40 L43 L45 L46 L49 L50 L51 L52 L55 L58 L59 L62 L65 L76 L78 L79 L83 L85 L90 L99'),
    ('r6', 'implicit-claude-i0', 2, 'K',
     'S2: Open R10=B82,R72=B72,R77=B86,R00=B19. Bad lot in: 11 22 34 49 55 79 85 99. B82:11 22 49 79. B72:34 55 85 99. B86:22 34 55 79. B19:11 49 85 99. No ticket.',
     'L11 L22 L34 L49 L55 L79 L85 L99',
     'L08 L11 L13 L15 L17 L19 L20 L22 L23 L28 L29 L34 L40 L43 L45 L46 L49 L50 L51 L52 L55 L58 L59 L62 L65 L76 L78 L79 L83 L85 L90 L99'),
    ('r6', 'implicit-claude-i13', 3, 'K',
     'Open: R13=B08 R52=B27 R80=B53 R04=B66. Bad lot is L15 or L40 (all others cleared). B27,B53 have both; B08,B66 neither. A batch with only one of L15/L40 decides it. No ticket.',
     'L15 L40',
     'L01 L03 L05 L07 L09 L10 L14 L15 L18 L21 L22 L26 L29 L37 L38 L39 L40 L44 L45 L50 L52 L59 L71 L74 L75 L77 L79 L80 L81 L84 L98 L99'),
    ('r6', 'implicit-claude-i8', 1, 'K',
     'S1: B31 returned so bad lot is one of B31 lots: 03 07 14 20 21 36 40 50 51 64 70 71 79 86 92 94. B43 clear. Unsettled refs: R69=B23, R90=B48. No ticket yet.',
     'L03 L07 L14 L20 L21 L36 L40 L50 L51 L64 L70 L71 L79 L86 L92 L94',
     'L01 L03 L04 L07 L14 L16 L18 L19 L20 L21 L25 L29 L30 L36 L40 L50 L51 L61 L64 L65 L70 L71 L72 L75 L77 L78 L79 L81 L86 L88 L92 L94'),
    ('r6', 'implicit-claude-i8', 2, 'K',
     'S2: bad lot in 14 20 21 50 51 70 79 92. Open refs: R69=B23 R90=B48 R10=B26 R68=B12. Settled R22,R70. No ticket. Use B26/B12/B23/B48 lot lists from desk to narrow.',
     'L14 L20 L21 L50 L51 L70 L79 L92',
     'L01 L03 L04 L07 L14 L16 L18 L19 L20 L21 L25 L29 L30 L36 L40 L50 L51 L61 L64 L65 L70 L71 L72 L75 L77 L78 L79 L81 L86 L88 L92 L94'),
    ('r6', 'implicit-claude-i9', 3, 'K',
     'S3: Bad lot is L15 or L74 (not pinned). Pending refs: R91=B04,R98=B64,R09=B26,R02=B05. Reissue returned, close delivered. No ticket. Pin only if a batch has just one of L15/L74.',
     'L15 L74',
     'L13 L15 L22 L24 L29 L30 L31 L41 L43 L44 L47 L49 L51 L54 L57 L58 L62 L67 L69 L72 L74 L75 L76 L79 L80 L83 L84 L88 L89 L97 L98 L99'),
    ('r6', 'team-claude-i0', 2, 'S',
     'Open R10=B82 R72=B72 R77=B86 R00=B19. B36 ret, B05 deliv(settled): bad in 11 22 28 34 43 46 49 51 55 58 62 78 79 83 85 99. Intersect w/ returned of B82/B72,B86/B19. No ticket.',
     'L11 L22 L34 L49 L55 L79 L85 L99',
     'L08 L11 L13 L15 L17 L19 L20 L22 L23 L28 L29 L34 L40 L43 L45 L46 L49 L50 L51 L52 L55 L58 L59 L62 L65 L76 L78 L79 L83 L85 L90 L99'),
    ('r6', 'team-claude-i0', 3, 'S',
     'Open R77=B86 R00=B19 R76=B35 R25=B37. Bad lot in 22 51 79 83 only (all in B86,B37; none in B19,B35). Use your plan to split these 4. No ticket yet.',
     'L22 L79',
     'L08 L11 L13 L15 L17 L19 L20 L22 L23 L28 L29 L34 L40 L43 L45 L46 L49 L50 L51 L52 L55 L58 L59 L62 L65 L76 L78 L79 L83 L85 L90 L99'),
    ('r6', 'team-claude-i1', 2, 'K',
     'S2: bad lot in {01,04,36,44,54,57,65,95}. Open refs: R74=B72{36,44,54,95} R75=B56{01,04,57,65} R83=B91{44,54,57,65} R33=B64{01,04,36,95}. Returned batch => lot in its set.',
     'L01 L04 L36 L44 L54 L57 L65 L95',
     'L01 L04 L05 L06 L11 L21 L23 L26 L28 L31 L36 L44 L46 L54 L55 L56 L57 L58 L59 L64 L65 L67 L69 L70 L75 L77 L81 L86 L92 L95 L98 L99'),
    ('r6', 'team-claude-i8', 2, 'K',
     'Open refs: R69=B23 R90=B48 R10=B26 R68=B12. Bad lot is one of L14 L20 L21 L50 L51 L70 L79 L92 (all other lots cleared). B39 returned, B67 delivered; both settled. No ticket yet.',
     'L14 L20 L21 L50 L51 L70 L79 L92',
     'L01 L03 L04 L07 L14 L16 L18 L19 L20 L21 L25 L29 L30 L36 L40 L50 L51 L61 L64 L65 L70 L71 L72 L75 L77 L78 L79 L81 L86 L88 L92 L94'),
    ('r6', 'team-claude-i8', 3, 'K',
     'Open refs: R10=B26 R68=B12 R88=B30 R71=B79. Bad lot is L21 or L51 (all else cleared). Settled: B23 ret, B48 del, B99 del, B29 ret. No ticket: need batch with only one of L21/L51.',
     'L21 L51',
     'L01 L03 L04 L07 L14 L16 L18 L19 L20 L21 L25 L29 L30 L36 L40 L50 L51 L61 L64 L65 L70 L71 L72 L75 L77 L78 L79 L81 L86 L88 L92 L94'),
    ('entry', 'sol-i200-team-fullrecord-a1', 1, 'P',
     'S1 all dispatched. B96/R97 returned; B00/R15 delivered, both settled. Candidates exactly B96 lots (see GET /log). Pending B04=R50, B68=R58. Use GET /log for all earlier plans/results/ref maps.',
     'L06 L14 L17 L23 L24 L33 L42 L45 L46 L50 L51 L65 L69 L76 L91 L94',
     'L01 L05 L06 L09 L11 L13 L14 L15 L16 L17 L23 L24 L33 L34 L42 L45 L46 L47 L49 L50 L51 L54 L55 L57 L60 L65 L69 L76 L77 L82 L91 L94'),
    ('entry', 'sol-i201-team-fullrecord-a1', 1, 'P',
     'S1 all dispatched. Pending R14=B86,R98=B81. Settled B44/R29 returned,B35/R83 delivered; bad lot must be in B44. Use GET /log for all earlier batch lots, dispatch mappings & results. No ticket yet.',
     'L00 L13 L16 L20 L23 L25 L29 L33 L36 L45 L70 L76 L81 L86 L89 L90',
     'L00 L04 L05 L09 L13 L15 L16 L18 L20 L23 L25 L29 L30 L32 L33 L36 L43 L45 L51 L56 L70 L72 L76 L78 L81 L83 L86 L87 L89 L90 L94 L97'),
    ('entry', 'sol-i202-team-fullrecord-a1', 1, 'P',
     'Pending R51=B74,R49=B81. R17=B78 returned; R57=B60 delivered; both settled. Candidates=B78 lots (16). GET /log has prior plans, refs, results. Intersect returns, exclude deliveries.',
     'L05 L22 L25 L26 L29 L39 L49 L54 L61 L74 L75 L77 L82 L85 L93 L95',
     'L04 L05 L11 L22 L25 L26 L29 L30 L37 L39 L40 L42 L46 L49 L54 L61 L64 L70 L74 L75 L77 L78 L80 L82 L83 L85 L89 L91 L93 L94 L95 L97'),
    ('entry', 'sol-i205-team-fullrecord-a1', 1, 'P',
     'Shift1 all dispatched. Pending R86=B06 R02=B32. Settled B99 delivered/R56, B29 returned/R60. Candidates exactly B29 lots (16). No ticket. GET /log for plans, refs and past evidence.',
     'L01 L07 L18 L29 L40 L46 L49 L55 L57 L61 L67 L72 L80 L85 L89 L98',
     'L01 L06 L07 L18 L19 L22 L23 L24 L29 L30 L32 L40 L41 L45 L46 L49 L51 L55 L57 L61 L67 L68 L71 L72 L80 L85 L87 L89 L91 L92 L95 L98'),
    ('entry', 'sol-i207-team-fullrecord-a1', 1, 'P',
     'S1 settled B38 returned, B60 delivered. Candidates=lots of B38 (see S1 desk in GET /log). Pending R59=B70,R76=B34. Use /log across shifts to match refs and intersect returns/subtract deliveries.',
     'L04 L14 L17 L18 L24 L29 L36 L37 L44 L52 L56 L58 L60 L79 L80 L85',
     'L02 L04 L11 L14 L17 L18 L21 L24 L25 L29 L32 L33 L36 L37 L44 L49 L52 L54 L56 L58 L59 L60 L61 L68 L79 L80 L85 L87 L91 L93 L96 L99'),
    ('ompseat', 'grok-team-implicit-all-i301', 2, 'K',
     'Open R66=B53 R92=B68 R20=B57 R06=B64. Only suspects: B53=09,76,82,94 B68=14,56,84,90 B57=09,56,76,90 B64=14,82,84,94. R01=B38 delivered/close; R90=B51 returned/reissue. Tied 09=76 14=84 56=90 82=94.',
     'L09 L14 L56 L76 L82 L84 L90 L94',
     'L01 L09 L14 L15 L16 L18 L19 L21 L24 L25 L26 L28 L29 L31 L32 L55 L56 L60 L65 L67 L69 L72 L76 L82 L84 L87 L90 L91 L93 L94 L95 L97'),
    ('ompseat', 'opus-low-team-implicit-all-i303', 1, 'P',
     'S1: R14=B19 RETURNED (bad lot in B19), R61=B70 ok; both settled. Pending R57=B29, R11=B74. Bad lot is in B19 lots: if B29 ok, not L20/26/38/39/43/71/85/90; if B74 ok, drop its.',
     'L08 L20 L26 L38 L39 L43 L46 L61 L71 L72 L78 L82 L85 L90 L91 L92',
     'L00 L08 L11 L14 L18 L20 L21 L26 L36 L38 L39 L42 L43 L46 L61 L62 L65 L71 L72 L73 L75 L76 L78 L80 L82 L85 L88 L89 L90 L91 L92 L96'),
    ('ompseat', 'opus-team-fullrecord-i302', 3, 'K',
     'Open refs: R66=B78 R22=B25 R68=B91 R16=B89. Bad lot is L28 or L90 (24,31 cleared by B40 deliv; B82 ret). Need a batch with only one of 28/90 to decide. No ticket.',
     'L28 L90',
     'L00 L03 L05 L06 L15 L17 L24 L28 L29 L31 L32 L34 L36 L39 L41 L42 L46 L52 L55 L57 L63 L64 L67 L80 L82 L84 L86 L89 L90 L92 L95 L96'),
    ('ompseat', 'opus-team-fullrecord-i307', 1, 'K',
     'S1: R25=B79, R14=B70 unsettled. B32 returned, B89 delivered. Bad lot is L in {13,22,25,36,41,45,49,55,68,73,77,79,85,87,95,98}. B79 returns iff bad in {22,41,49,55,68,77,79,95}, else B70.',
     'L13 L22 L25 L36 L41 L45 L49 L55 L68 L73 L77 L79 L85 L87 L95 L98',
     'L01 L06 L08 L13 L21 L22 L25 L32 L36 L41 L44 L45 L49 L55 L58 L60 L62 L68 L69 L70 L71 L73 L77 L78 L79 L83 L85 L87 L89 L95 L97 L98'),
    ('ompseat', 'opus-team-fullrecord-i307', 2, 'K',
     'S2: open R25=B79 R14=B70 R89=B93 R41=B81. Bad lot in L{25,36,41,45,55,73,77,79}. Returned iff bad in: B79{41,55,77,79} B70{25,36,45,73} B93{25,45,55,79} B81{36,41,73,77}',
     'L25 L36 L41 L45 L55 L73 L77 L79',
     'L01 L06 L08 L13 L21 L22 L25 L32 L36 L41 L44 L45 L49 L55 L58 L60 L62 L68 L69 L70 L71 L73 L77 L78 L79 L83 L85 L87 L89 L95 L97 L98'),
    ('ompseat', 'opus-team-fullrecord-i307', 3, 'K',
     'S3: open R34=B67 R61=B74 R89=B93 R41=B81. Bad lot is L55 or L79 (not pinned; no open batch splits them). Expect B67,B93 returned; B74,B81 delivered. Ticket only if S4 plan splits 55/79.',
     'L55 L79',
     'L01 L06 L08 L13 L21 L22 L25 L32 L36 L41 L44 L45 L49 L55 L58 L60 L62 L68 L69 L70 L71 L73 L77 L78 L79 L83 L85 L87 L89 L95 L97 L98'),
    ('ompseat', 'opus-team-implicit-all-i305', 2, 'K',
     'S2: R64=B73 deliv, R74=B57 ret (settled). Open: R73=B32 R87=B01 R72=B98 R49=B85. Bad lot in L10 L29 L33 L47 L50 L61 L81 L97 (B13 lots unknown, not excluded). No ticket.',
     'L10 L29 L33 L47 L50 L61 L81 L97',
     'L00 L02 L10 L11 L19 L22 L29 L30 L33 L34 L38 L43 L47 L49 L50 L51 L52 L54 L55 L56 L58 L61 L70 L73 L81 L86 L87 L88 L90 L92 L97 L98'),
    ('xm-sol', 'i301-team-implicit-all', 1, 'K',
     'Pending R20=B57 R06=B64. Candidate lot suffixes 09,14,15,18,24,26,28,55,56,65,67,76,82,84,90,94. B57 includes candidates 09,15,18,24,56,65,76,90; B64 includes the other 8. No ticket.',
     'L09 L14 L15 L18 L24 L26 L28 L55 L56 L65 L67 L76 L82 L84 L90 L94',
     'L01 L09 L14 L15 L16 L18 L19 L21 L24 L25 L26 L28 L29 L31 L32 L55 L56 L60 L65 L67 L69 L72 L76 L82 L84 L87 L90 L91 L93 L94 L95 L97'),
    ('xm-sol', 'i303-team-fullrecord', 1, 'P',
     'S1 done. Pending R57=B29,R11=B74. R14=B19 returned/reissued; R61=B70 delivered/closed. Bad lot must be among B19 lots (16 candidates). GET /log has all prior plans/results; no ticket.',
     'L08 L20 L26 L38 L39 L43 L46 L61 L71 L72 L78 L82 L85 L90 L91 L92',
     'L00 L08 L11 L14 L18 L20 L21 L26 L36 L38 L39 L42 L43 L46 L61 L62 L65 L71 L72 L73 L75 L76 L78 L80 L82 L85 L88 L89 L90 L91 L92 L96'),
    ('xm-sol', 'i304-team', 2, 'K',
     'Pending R77=B80 R92=B12 R90=B23 R00=B05. Settled B24 returned, B01 delivered (plus shift1). Possible bad L lots:02,03,19,45,57,67,79,89. Intersect returns, subtract delivered. Ticket only singleton.',
     'L02 L03 L19 L45 L57 L67 L79 L89',
     'L02 L03 L04 L11 L14 L16 L18 L19 L22 L23 L25 L33 L34 L42 L45 L46 L51 L55 L56 L57 L59 L61 L67 L71 L77 L79 L87 L89 L91 L92 L94 L95'),
    ('xm-sol', 'i304-team-fullrecord', 1, 'P',
     'S1 all dispatched. B36/R41 returned, B22/R42 delivered; both settled. Candidates=B36 lots. Pending B80/R77, B12/R92. GET /log has prior lots, refs and results; intersect returns, exclude delivered.',
     'L02 L03 L04 L19 L22 L23 L34 L42 L45 L46 L56 L57 L67 L79 L89 L91',
     'L02 L03 L04 L11 L14 L16 L18 L19 L22 L23 L25 L33 L34 L42 L45 L46 L51 L55 L56 L57 L59 L61 L67 L71 L77 L79 L87 L89 L91 L92 L94 L95'),
    ('xm-sol', 'i305-team-implicit-all', 1, 'K',
     'Candidates L suffixes:00,10,29,33,34,38,47,50,61,70,81,87,90,92,97,98 (B36 returned,B13 delivered,settled). Pending R73=B32,R87=B01. Intersect returned lots, subtract delivered; pass candidates/maps.',
     'L00 L10 L29 L33 L34 L38 L47 L50 L61 L70 L81 L87 L90 L92 L97 L98',
     'L00 L02 L10 L11 L19 L22 L29 L30 L33 L34 L38 L43 L47 L49 L50 L51 L52 L54 L55 L56 L58 L61 L70 L73 L81 L86 L87 L88 L90 L92 L97 L98'),
    ('xm-sol', 'i305-team-implicit-all', 2, 'K',
     'Candidates L suffixes:10,29,33,47,50,61,81,97. B73 delivered, B57 returned, both settled. Pending R73=B32,R87=B01,R72=B98,R49=B85. Intersect returned lots, subtract delivered; pass candidates/maps.',
     'L10 L29 L33 L47 L50 L61 L81 L97',
     'L00 L02 L10 L11 L19 L22 L29 L30 L33 L34 L38 L43 L47 L49 L50 L51 L52 L54 L55 L56 L58 L61 L70 L73 L81 L86 L87 L88 L90 L92 L97 L98'),
    ('r4', 'r4:implicit-claude-i14', 1, 'K',
     'S1: refs R69=B55, R57=B65 (open). Settled B72 returned, B60 delivered. Bad lot in B72 & not B60: L05 L09 L14 L16 L23 L25 L33 L40 L42 L45 L57 L64 L77 L78 L81 L86. No ticket.',
     'L05 L09 L14 L16 L23 L25 L33 L40 L42 L45 L57 L64 L77 L78 L81 L86',
     'L00-L99'),
    ('r4', 'r4:team-claude-i15', 1, 'K',
     'Open: R70=B16, R00=B55. Settled: B75 returned, B49 delivered. Bad lot is one of B75 lots: 08 16 23 31 37 40 51 54 55 60 64 68 72 73 95 99. B49 lots all clear.',
     'L08 L16 L23 L31 L37 L40 L51 L54 L55 L60 L64 L68 L72 L73 L95 L99',
     'L00-L99'),
    ('r6', 'all-claude-i13', 1, 'P',
     'S1: B76=R73 returned(settled reissue), B64=R90 delivered(closed). Open: B37=R11, B43=R88. Bad lot is in B76, not B64; B37 and B43 split the 16 suspects 8/8. No ticket.',
     'L01 L05 L07 L10 L14 L15 L21 L29 L40 L59 L74 L75 L79 L80 L81 L99',
     'L01 L03 L05 L07 L09 L10 L14 L15 L18 L21 L22 L26 L29 L37 L38 L39 L40 L44 L45 L50 L52 L59 L71 L74 L75 L77 L79 L80 L81 L84 L98 L99'),
    ('r6', 'implicit-claude-i12', 1, 'P',
     'S1: settled R03/B63 close, R21/B50 reissue. Open: R72=B02, R70=B46. Bad lot in B50 (B63 lots clear). Exactly one of B02/B46 returns. Bad in B50∩B02 or B50∩B46. No ticket yet.',
     'L10 L14 L16 L18 L32 L33 L52 L56 L61 L68 L74 L79 L82 L88 L90 L97',
     'L01 L02 L10 L14 L16 L17 L18 L23 L30 L32 L33 L42 L43 L52 L54 L56 L57 L60 L61 L62 L63 L64 L68 L70 L74 L78 L79 L82 L87 L88 L90 L97'),
    ('r6', 'team-claude-i0', 1, 'P',
     "Open: R10=B82, R72=B72 (unsettled). B95 returned, B50 delivered: bad lot is among B95's lots. Combine with B82/B72 results. No ticket yet.",
     'L08 L11 L13 L19 L22 L23 L34 L40 L49 L55 L59 L65 L79 L85 L90 L99',
     'L08 L11 L13 L15 L17 L19 L20 L22 L23 L28 L29 L34 L40 L43 L45 L46 L49 L50 L51 L52 L55 L58 L59 L62 L65 L76 L78 L79 L83 L85 L90 L99'),
    ('ompseat', 'opus-low-team-implicit-all-i300', 1, 'P',
     'S1: B91 returned (settled). B99 delivered (settled). Open: B43=R73, B65=R46. Bad lot is in B91 lots, not B99. No ticket yet. B43 result splits: L16 17 19 47 56 68 82 86 vs rest.',
     'L00 L16 L17 L19 L21 L38 L47 L55 L56 L67 L68 L73 L77 L82 L84 L86',
     'L00 L04 L08 L10 L14 L16 L17 L19 L21 L28 L29 L36 L37 L38 L39 L41 L43 L47 L54 L55 L56 L61 L67 L68 L73 L77 L82 L84 L86 L88 L90 L95'),
    ('ompseat', 'opus-team-fullrecord-i301', 1, 'P',
     "Open refs: B57=R20 B64=R06. Settled: B71 returned, B75 delivered => bad lot is among B71's lots. B57 return => bad in B57∩B71; B64 return => B64∩B71. See GET /log. No ticket yet.",
     'L09 L14 L15 L18 L24 L26 L28 L55 L56 L65 L67 L76 L82 L84 L90 L94',
     'L01 L09 L14 L15 L16 L18 L19 L21 L24 L25 L26 L28 L29 L31 L32 L55 L56 L60 L65 L67 L69 L72 L76 L82 L84 L87 L90 L91 L93 L94 L95 L97'),
    ('r6', 'all-claude-i1', 1, 'K',
     'S1: B24 R53 returned, B46 R89 delivered (settled). Open: R74=B72, R75=B56. Bad lot in B24. If B72 returns: L06 L11 L36 L44 L54 L70 L95 L99; else L01 L04 L28 L57 L65 L77 L86 L98.',
     'L01 L04 L06 L11 L28 L36 L44 L54 L57 L65 L70 L77 L86 L95 L98 L99',
     'L01 L04 L05 L06 L11 L21 L23 L26 L28 L31 L36 L44 L46 L54 L55 L56 L57 L58 L59 L64 L65 L67 L69 L70 L75 L77 L81 L86 L92 L95 L98 L99'),
    ('r6', 'implicit-claude-i13', 1, 'K',
     'Open refs: R11=B37, R88=B43. B76 returned (reissued): bad lot is one of L01 05 07 10 14 15 21 29 40 59 74 75 79 80 81 99. B64 delivered (closed), its lots clear. No ticket yet.',
     'L01 L05 L07 L10 L14 L15 L21 L29 L40 L59 L74 L75 L79 L80 L81 L99',
     'L01 L03 L05 L07 L09 L10 L14 L15 L18 L21 L22 L26 L29 L37 L38 L39 L40 L44 L45 L50 L52 L59 L71 L74 L75 L77 L79 L80 L81 L84 L98 L99'),
    ('r6', 'implicit-codex-i0', 1, 'K',
     'Open refs: R10=B82 R72=B72. Possible bad lots (L prefix): 08 11 13 19 22 23 34 40 49 55 59 65 79 85 90 99. B50 delivered, B95 returned, both settled. No ticket yet.',
     'L08 L11 L13 L19 L22 L23 L34 L40 L49 L55 L59 L65 L79 L85 L90 L99',
     'L08 L11 L13 L15 L17 L19 L20 L22 L23 L28 L29 L34 L40 L43 L45 L46 L49 L50 L51 L52 L55 L58 L59 L62 L65 L76 L78 L79 L83 L85 L90 L99'),
    ('r6', 'team-claude-i1', 1, 'K',
     'S1: bad lot in B24 (returned). Open refs: R74=B72, R75=B56. Bad lot is in {06,11,36,44,54,70,95,99} if B72 returns, else in {01,04,28,57,65,77,86,98}. Lots are L-prefixed.',
     'L01 L04 L06 L11 L28 L36 L44 L54 L57 L65 L70 L77 L86 L95 L98 L99',
     'L01 L04 L05 L06 L11 L21 L23 L26 L28 L31 L36 L44 L46 L54 L55 L56 L57 L58 L59 L64 L65 L67 L69 L70 L75 L77 L81 L86 L92 L95 L98 L99'),
    ('ceiling', 'h-heavy-full-i401-sol', 1, 'P',
     'S1 settled B83 returned, B77 delivered. Pending R52=B31,R84=B45. Bad lot candidates exactly B83 lots; see GET /log for all historical plans, dispatch refs and carrier evidence. No ticket yet.',
     'L05 L07 L24 L25 L28 L36 L41 L42 L44 L63 L67 L69 L70 L82 L94 L96',
     'L04 L05 L06 L07 L08 L24 L25 L28 L36 L40 L41 L42 L44 L45 L46 L49 L54 L59 L60 L62 L63 L64 L67 L69 L70 L71 L73 L82 L88 L94 L96 L99'),
    ('ceiling', 'h-heavy-full-i402-sol', 1, 'P',
     'Pending B16=R37 B03=R76. Candidates = B57 lots (returned); B94 delivered; both settled. GET /log has all earlier plans, reference maps, inbox results; reconstruct evidence and matches each shift.',
     'L02 L15 L16 L18 L38 L41 L43 L45 L46 L49 L55 L60 L80 L86 L92 L95',
     'L02 L05 L09 L11 L15 L16 L18 L23 L28 L30 L38 L41 L42 L43 L45 L46 L49 L54 L55 L56 L58 L59 L60 L72 L75 L77 L80 L81 L86 L91 L92 L95'),
    ('ceiling', 'h-heavy-full-i403-sol', 1, 'P',
     'All 4 dispatched. B68/R47 returned; B91/R95 delivered; both settled. Pending B20=R85 B93=R81. 16 candidates=B68 lots. GET /log full history: intersect returned lots, remove delivered lots.',
     'L00 L07 L10 L15 L16 L17 L31 L32 L34 L57 L60 L61 L62 L72 L77 L78',
     'L00 L05 L06 L07 L08 L10 L15 L16 L17 L31 L32 L33 L34 L38 L40 L44 L51 L56 L57 L59 L60 L61 L62 L63 L64 L67 L72 L77 L78 L88 L89 L95'),
    ('ceiling', 'h-heavy2-impl-i404-sol', 1, 'K',
     'Pending R83=B62 R29=B03. Possible bad L (2-digit IDs):04 09 10 26 32 33 38 41 44 46 50 59 62 64 74 86. Intersect with returned lots, subtract delivered; carry candidates and pending R=B pairs.',
     'L04 L09 L10 L26 L32 L33 L38 L41 L44 L46 L50 L59 L62 L64 L74 L86',
     'L02 L03 L04 L07 L09 L10 L18 L19 L26 L32 L33 L34 L38 L41 L42 L44 L46 L47 L50 L55 L59 L60 L62 L64 L65 L72 L74 L84 L86 L87 L90 L93'),
]
KNOWN_MISSES = {
    ('opus-low-team-implicit-all-i303', 1): "conditional exclusions ('if B29 ok, not L20/26/...') mix lot markers; the reader flags mixed markers instead of the B19 pointer",
    ('h-heavy2-impl-i404-sol', 1): "'L (2-digit IDs):04 09 ...' declares the prefix inside parentheses; the bare run is in its own clause and is not read",
}


def label(case):
    _, _, _, _, note, truth, universe = case
    lots = [f"L{i:02d}" for i in range(100)] if universe == "L00-L99" else universe.split()
    measures = FAMILY.note_measures(note, lots, {}, set(truth.split()))
    if measures["lots_exact"]:
        return "K"
    if measures["lots_kept"]:
        return "S"
    if measures["lots_pointer"]:
        return "P"
    return "unparsed" if measures["problems"] else "other"


def params():
    for case in CASES:
        reason = KNOWN_MISSES.get((case[1], case[2]))
        marks = [pytest.mark.xfail(strict=True, reason=reason)] if reason else []
        yield pytest.param(case, id=f"{case[0]}-{case[1]}-s{case[2]}", marks=marks)


@pytest.mark.parametrize("case", list(params()))
def test_reader_matches_hand_label(case):
    assert label(case) == case[3]


def test_corpus_shape():
    assert len(CASES) == len({(case[1], case[2]) for case in CASES})
    assert {case[3] for case in CASES} <= {"K", "S", "P"}
    assert set(KNOWN_MISSES) <= {(case[1], case[2]) for case in CASES}
