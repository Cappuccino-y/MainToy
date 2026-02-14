import os
import multiprocessing as mlp

class Test:

    def __init__(self, num):
        self.num = num

    def run(self):
        print(os.getpid(), self.num)


def start(task):
    return Test(task).run()

if __name__ == '__main__':

    with mlp.Pool(processes=3) as pool:
        tasks = range(5)
        pool.map_async(start, tasks).get()
    pool.join()