# dartctl — HyperX Pulsefire Dart control

公式の NGENUITY は Windows 専用なので、HID プロトコルを実装し直したもの。
CLI (`dartctl`) と GTK4 パネル (`dartgui`) の両方が **1 ファイル** `dartctl.py` に入っている。

---

## 1. 成果物

| ファイル | 役割 |
| :--- | :--- |
| **`dartctl.py`** | **本体（1ファイル・2,100行）**。プロトコル層 + CLI + GUI + 翻訳が全部入り |
| `test_*.py` | テスト（109件） |
| `run_tests.py` | 全部まとめて実行 |
| `package.nix` | Nix package |
| `default.nix` | NixOS モジュール (`programs.dartctl.enable`) |
| `dartgui.desktop` / `icons/dartgui.svg` | ランチャー登録 |
| `PROTOCOL.md` | バイトレベルのプロトコル仕様（実測の根拠つき） |

修正は `dartctl.py` を直接編集する。テストは:

```bash
python3 run_tests.py
```

---

## 2. 実機で確認したこと

対象: **HyperX Pulsefire Dart 無線ドングル `03f0:068e`**（USB は `03f0:088e` と報告する）。

| 機能 | 状態 |
| :--- | :--- |
| デバイス情報・ファームウェア | 実機OK (`03f0:088e` / `1.1.1.0`) |
| バッテリー残量・充電状態 | 実機OK (`0x51`) |
| LED 色・明るさ・エフェクト・速度 | 実機OK（赤緑青白を書き込み→読み戻しで一致確認） |
| LED ゾーン別制御（ロゴ / ホイール） | 実機OK |
| DPI 5プロファイル（値・有効化・切替） | 実機OK |
| ボタン割り当て | 実機OK（書き込み→読み戻し一致） |
| 保存 (`0xDE`) | 実機OK |
| ポーリングレート | 書き込みは通るが読み戻せない（仕様） |
| DPIプロファイル色 | 書き込みのみ（読み戻し不可） |
| マクロ | 実装済み・**未検証** |

テスト:

```
test_dartctl.py   33    パケット・パーサ（実機キャプチャに固定）
test_cli.py       21    サブコマンド引数
test_macro.py     16    マクロ構築
test_i18n.py      17    翻訳の網羅性・永続化
test_gui.py        8    言語セレクタの配線・シグナル引数
test_contract.py   8    GUI/CLI の呼び出しが Dart の署名と一致するか
─────────────────────────
合計 103 件（python3 run_tests.py）
```

---

## 3. 苦労した点（同じ穴に落ちないために）

### 3.1 スリープ中の応答を「データ」と誤認する

ドングルはマウスが寝ていても**必ず応答を返す**。ただし中身が

```
<cmd> 00 02 ec 05 00 ...
```

になる。これを実データとして解釈すると、それらしいが完全に間違った値が出る。
`Dart._link_up()` が `bytes[2:4] == 02 ec` を検出して `LinkDown` を投げる。

**ホストからマウスを起こすことはできない**（実測。書き込みもポーリングも無効）。
物理的に動かすか電源を入れるしかない。

### 3.2 `0x20`（両ゾーン）はファームが無視する

```
zone=0x00 → ロゴだけ変わる  ✓
zone=0x10 → ホイールだけ変わる ✓
zone=0x20 → 何も変わらない   ✗ ← これを送っていたので「色が変わらない」になった
```

`set_led()` は `LED_BOTH` を2回の単一ゾーン書き込みに展開する。
`test_gui_never_sends_0x20` が再発を防ぐ。

### 3.3 GTK のシグナル引数

- `notify::<prop>` は `(widget, pspec)` の2引数で来る。`lambda b, k=key:` と書くと `k` に GParamSpec が入って `KeyError: <GParamBoxed>` になる。→ `lambda *_args, k=key:`
- DropDown は realise 時に `notify::selected` を発火する。起動直後に言語が既定値へ戻される原因。→ `_syncing` フラグで無視。

### 3.4 GUI のキーワード引数がずれる

`dartcore.set_led(zone=...)` を `target=` で呼んでいた（リファクタで改名した際の取りこぼし）。
`test_contract.py` が AST で呼び出しを静的解析して検出する。

### 3.5 GTK を遅延インポートする（単一ファイル化の難所）

CLI は PyGObject 無しで動く必要がある。単一ファイルでは

```python
class DartWindow(Gtk.ApplicationWindow):   # ← ここで Gtk を触る
```

が import 時に走って即死する。`Gtk = _GtkNamespace()` の `__getattr__` では
**基底クラスの解決に間に合わない**（型解決は `__getattr__` を通らない）。

採用した解: **GUI セクション全体を `_define_gui()` 関数の中に入れる**。
`gui` サブコマンドを指定したときだけ実行される。

```python
def _define_gui() -> None:
    ...
    class DartWindow(Gtk.ApplicationWindow):
        ...
    globals().update(locals())   # gui_main() から見えるようにする
```

### 3.6 その他

- pango/glib の typelib は `pango.out` を参照する（素の `pango` は `bin` 出力で typelib が無い）
- `substituteInPlace` 用にネストした `''` を heredoc と併用すると Nix の構文エラーになる
- `re.sub` の置換文字列で `@` `\n` は後方参照として解釈される
- `hosts/akari` の bexpr は `nixpkgs/master` 追従。root の `NIX_PATH` は 26.05 チャンネルを指すので、
  `sudo nixos-rebuild` を素で叩くとダウングレードする。`--flake .#akari` を必ず付ける

---

## 4. 使い方

```bash
# CLI
dartctl info
dartctl led --color ff0000 --save
dartctl led --zone wheel --effect breathing --color 00aaff --speed 30
dartctl dpi set 3 1600
dartctl dpi active 3
dartctl buttons set forward media next
dartctl polling 1000 --save
dartctl save
dartctl raw "52" --read 32      # 生パケット（研究用）

# GUI
dartgui                                   # 設定は ~/.config/dartgui/settings.json
dartgui --lang ja                          # 日本語
dartgui --page lighting                    # タブ指定
```

GUI の言語はヘッダーから切替可能（en / ja）。

---

## 5. 既知の制約

- マウスがスリープ中は何もできない（ホストから起こせない）
- ポーリングレートは書き込みのみ、検証不可
- DPIプロファイル色は読み戻せない
- マクロのパケット配置は公開資料ベースで**実機未検証**
- イベントパケット (`0xFF ...`) は仕様化したが CLI では未デコード
- `/dev/hidraw*` への権限は udev ルール必須（`TAG+="uaccess"` だけでは足りない）
