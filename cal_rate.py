import math
import sympy
from scipy.optimize import brentq
import sys

# coupon=0.0276069/0.03*0.03
# coupon=0.027769/0.03*0.03
coupon=0.03
principal = 100
rate=1
year=10

flag=int(input("0代表输入期货价格计算收益率，1代表输入收益率计算期货价格 \n"))

if flag:
    market_coupon = float(input("请输入收益率:\n"))/100



    target_price = 0

    for i in range(1, year):
        target_price += principal * coupon / ((1 + market_coupon) ** i)

    target_price += (1 + coupon) * principal / ((1 + market_coupon) ** year)

    print("{}%对应的期货价格为{}\n".format(market_coupon*100,target_price*rate))

elif ~flag:
    target=float(input("请输入期货价格:\n"))


    def eqn(x, target, principal, coupon):
        target_price = 0
        for i in range(1, year):
            target_price += principal * coupon / ((1 + x) ** i)
        target_price += (1 + coupon) * principal / ((1 + x) ** year)
        return target_price*rate - target


    solution = brentq(eqn, 0, 3, args=(target, principal, coupon))
    print("对应的收益率为{:.5f}%\n".format(solution*100))



else:
    print("不合法输入\n")

while True:
    user_input = input("输入 Q 退出程序： \n")
    if user_input.lower() == 'q':
        sys.exit()