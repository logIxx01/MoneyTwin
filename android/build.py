"""Сборка MoneyTwin_Kaspi.apk без Gradle: нужны только Android SDK (build-tools, platforms/android-35) и JDK из Android Studio.

python android/build.py --key C:\\папка\\ключ.jks [--out ФАЙЛ.apk] [--url АДРЕС]

Адрес облака берётся из cloud.txt рядом с программой. Ключ подписи хранится вне репозитория: файл --key и рядом файл
с тем же именем и расширением .txt с паролем. Если ключа нет, он создаётся. Ключ нужно сберечь: подписанная другим
ключом версия не установится поверх прежней."""
import argparse
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from urllib.parse import urlsplit
from xml.sax.saxutils import escape

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SDK = Path(os.environ.get('ANDROID_HOME') or Path(os.environ['LOCALAPPDATA']) / 'Android' / 'Sdk')
JDK = Path(os.environ.get('JAVA_HOME') or r'C:\Program Files\Android\Android Studio\jbr') / 'bin'


def run(*command):
    done = subprocess.run([str(x) for x in command], capture_output=True, text=True, encoding='utf-8', errors='replace')
    if done.returncode:
        sys.exit(f'{Path(str(command[0])).name}: {done.stdout}\n{done.stderr}')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--key', type=Path, required=True)
    parser.add_argument('--out', type=Path, default=ROOT.parent / 'Android' / 'MoneyTwin_Kaspi.apk')
    parser.add_argument('--url')
    parser.add_argument('--test', action='store_true', help='разрешить http: только для проверки на эмуляторе')
    args = parser.parse_args()
    url = args.url or next(line.strip() for line in (ROOT.parent / 'cloud.txt').read_text('utf-8-sig').splitlines()
                           if line.strip().startswith('http'))
    if urlsplit(url).scheme != 'https' and not args.test:
        sys.exit('Адрес облака должен начинаться с https.')
    if ROOT in args.key.resolve().parents:
        sys.exit('Ключ подписи нельзя хранить в папке исходников.')
    tools = max((SDK / 'build-tools').iterdir(), key=lambda p: [int(x) for x in p.name.split('.') if x.isdigit()])
    platform = SDK / 'platforms' / 'android-35' / 'android.jar'
    password = args.key.with_suffix('.txt')
    if not args.key.exists():
        args.key.parent.mkdir(parents=True, exist_ok=True)
        password.write_text(secrets.token_urlsafe(24), 'utf-8')
        run(JDK / 'keytool.exe', '-genkeypair', '-keystore', args.key, '-storepass:file', password, '-alias', 'moneytwin',
            '-keyalg', 'RSA', '-keysize', '3072', '-validity', '10000', '-dname', 'CN=MoneyTwin')
    with tempfile.TemporaryDirectory(prefix='mt_apk_') as folder:
        work = Path(folder)
        shutil.copytree(HERE, work / 'app')  # инструменты Android на Windows не открывают пути с необычными буквами
        app, res = work / 'app', work / 'app' / 'res'
        (res / 'values' / 'cloud.xml').write_text(f'<resources><string name="cloud_url">{escape(url)}</string></resources>', 'utf-8')
        if args.test:
            network = res / 'xml' / 'network.xml'
            network.write_text(network.read_text('utf-8').replace('"false"', '"true"'), 'utf-8')
        run(tools / 'aapt2.exe', 'compile', '--dir', res, '-o', work / 'res.zip')
        run(tools / 'aapt2.exe', 'link', '-I', platform, '--manifest', app / 'AndroidManifest.xml', '--java', work / 'gen',
            '-o', work / 'app.apk', work / 'res.zip')
        sources = list((app / 'src').rglob('*.java')) + list((work / 'gen').rglob('*.java'))
        run(JDK / 'javac.exe', '-encoding', 'UTF-8', '-source', '11', '-target', '11', '-nowarn', '-Xlint:-options',
            '-cp', platform, '-d', work / 'classes', *sources)
        run(JDK / 'jar.exe', 'cf', work / 'classes.jar', '-C', work / 'classes', '.')
        run(JDK / 'java.exe', '-cp', tools / 'lib' / 'd8.jar', 'com.android.tools.r8.D8', '--release', '--lib', platform,
            '--min-api', '26', '--output', work, work / 'classes.jar')
        with zipfile.ZipFile(work / 'app.apk', 'a', zipfile.ZIP_DEFLATED) as package:
            package.write(work / 'classes.dex', 'classes.dex')
        run(tools / 'zipalign.exe', '-f', '4', work / 'app.apk', work / 'aligned.apk')
        signer = (JDK / 'java.exe', '-jar', tools / 'lib' / 'apksigner.jar')
        run(*signer, 'sign', '--ks', args.key, '--ks-pass', f'file:{password}', '--out', work / 'signed.apk', work / 'aligned.apk')
        run(*signer, 'verify', '--min-sdk-version', '26', work / 'signed.apk')
        args.out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(work / 'signed.apk', args.out)
    print(f'{args.out} — {args.out.stat().st_size // 1024} КБ')


if __name__ == '__main__':
    main()
