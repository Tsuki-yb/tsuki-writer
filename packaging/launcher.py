if __name__ == "__main__":
    from multiprocessing import freeze_support

    freeze_support()
    from wordplotter.__main__ import main

    raise SystemExit(main())
