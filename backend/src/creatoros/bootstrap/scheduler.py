"""CreatorOS Scheduler 占位入口。"""

import time


def main() -> None:
    """维持独立调度进程边界，后续在此加入复核和同步任务。"""

    while True:
        time.sleep(60)


if __name__ == "__main__":
    main()
