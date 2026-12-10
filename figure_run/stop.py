import argparse
from .common import RUN, FLAGS, iso, textfile, event

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('reason')
    args = parser.parse_args()
    # The file is the cross-process signal; the launcher need not be contacted.
    textfile(RUN / 'STOP_NEW_REQUESTS', args.reason + '\n')
    event(RUN, 'stop', reason=args.reason, source='stop_cli')
    print('PASS: new papers and requests stopped; in-flight calls may finish.')

if __name__ == '__main__':
    main()
