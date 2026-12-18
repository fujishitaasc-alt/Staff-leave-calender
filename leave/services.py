def clock(n):
    return f"{n//60:02d}:{n%60:02d}"


def overlaps(leaves, role, threshold):
    rows = [r for r in leaves if r.staff.role == role]
    points = sorted({p for r in rows for interval in r.intervals() for p in interval})
    result = []
    for a, b in zip(points, points[1:]):
        people = {
            r.staff_id for r in rows if any(x < b and a < y for x, y in r.intervals())
        }
        if not people:
            continue
        count = len(people)
        if result and result[-1]["end"] == a and result[-1]["count"] == count:
            result[-1]["end"] = b
            result[-1]["label"] = clock(result[-1]["start"]) + "〜" + clock(b)
        else:
            result.append(
                {
                    "start": a,
                    "end": b,
                    "label": clock(a) + "〜" + clock(b),
                    "count": count,
                    "warn": threshold is not None and count >= threshold,
                }
            )
    return result


# 1日の休み人数を「半人分」の単位で数える。全休=2（1人）、半休=1（0.5人）。
# 時間休は今のところ数えない。
HALVES = {"FULL": 2, "AM": 1, "PM": 1}


def people_label(halves):
    return str(halves // 2) if halves % 2 == 0 else f"{halves / 2:.1f}"


def daily_total(leaves, role, threshold):
    per_person = {}
    for r in leaves:
        if r.staff.role == role and r.kind in HALVES:
            # 同じ人が午前休と午後休を入れても1人分までにする
            per_person[r.staff_id] = min(
                2, per_person.get(r.staff_id, 0) + HALVES[r.kind]
            )
    halves = sum(per_person.values())
    return {
        "halves": halves,
        "label": people_label(halves),
        "warn": threshold is not None and halves >= threshold * 2,
    }
