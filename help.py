import sys
data = sys.stdin.read().strip().split()

n = int(data[0])
k = int(data[1])
a = list(map(int, data[2:2 + n]))

# 按与 k 的奇偶性分类
same = []  # 与 k 同奇偶
diff = []  # 与 k 不同奇偶
for x in a:
    if (x & 1) == (k & 1):
        same.append(x)
    else:
        diff.append(x)

cnt_same = len(same)
cnt_diff = len(diff)
max_pairs = min(n // 2, cnt_same)

print(max_pairs)
# if max_pairs == 0:
#     return

# 构造配对：先配 same 与 diff，再配 same 内部
# 最多配 d 对 same-diff
d = min(cnt_diff, min(cnt_same, max_pairs))
pairs = []

# same-diff 配对
for i in range(d):
    pairs.append((same[i], diff[i]))

# 剩余 same 内部配对
remaining = same[d:]  # 剩下的 same
need = max_pairs - d
for i in range(0, 2 * need, 2):
    pairs.append((remaining[i], remaining[i + 1]))

# 输出
for x, y in pairs:
    print(x, y)