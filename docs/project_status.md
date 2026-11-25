# プロジェクト現況・技術課題・ロードマップ

最終更新: 2026-11-25

本書は、LineMap Engine GTFS Visual Platform の最新の実装状況、アーキテクチャ上の技術課題、および今後の開発ロードマップをまとめたドキュメントです。

---

## 1. エグゼクティブサマリ

- **基本機能**: GTFS ZIP 解析、GeoJSON 生成、MapLibre GL JS による地図可視化、GTFS-RT Vehicle Positions の定期取得・車両位置表示は安定稼働。
- **複数 GTFS 管理**: `gtfs_id` によるデータセット単位の登録・選択・個別設定・削除機能、SQLite (`data/linemap.db`) への状態復元、名前空間プレフィックスによる ID 衝突防止を実装済み。
- **表示・操作性**: 路線一覧検索、停留所名/IDリアルタイム検索、往復路線統合（中心線近似計算・カラー選択）、長距離便（高速バス等）フィルタ、今日の運行便時刻表示、PNG エクスポート、ベースマップスタイル切替（Liberty / Bright / Positron）を実装済み。
- **テスト基盤**: `pytest` による GTFS 解析、DataStore のキャッシュ・永続化、GTFS-RT（gzip / TripUpdate 遅延）、名前空間プレフィックスの単体テストを整備済み。

---

## 2. 実装状況詳細

### 2.1 バックエンド (`app/`)

- **GTFS 静的解析 (`app/gtfs.py`)**:
  - ZIP 内の階層フォルダー探索、UTF-8 / UTF-8 BOM / CP932 / Shift_JIS エンコーディング自動判別。
  - `agency.txt`、`routes.txt`、`trips.txt`、`stops.txt`、`shapes.txt`、`stop_times.txt`、`calendar.txt`、`calendar_dates.txt` の解析。
  - `shapes.txt` がない場合は停留所連結線レイヤーで線形を表示し、路線形状としては複製しない（二重描画の回避）。
  - 全 trip の `shape_id` から路線形状を生成するため、運行日でない路線も形状を保持。
  - 路線色の自動補完、`parent_station` による停留所名解決。
  - 本日の日付・曜日に運行される便の時刻判定（`calendar.txt` / `calendar_dates.txt` 基準）。
  - `stop_times.txt` を1パスで読み込み、ループ路線でも同一停留所の各通過時刻を保持。
- **複数 GTFS & 永続化 (`app/storage.py`)**:
  - `DataStore` によるインメモリ保持 + SQLite `blobs` テーブル永続化。
  - `active_map_data()` によるアクティブ GTFS の GeoJSON 統合と `{gtfs_id}:` プレフィックス付与。統合結果はキャッシュし、更新・削除・表示切替時に無効化。
  - 軽量アクセサ (`dataset_meta()`, `trip_to_route()`) により、大きな GeoJSON のコピーを避けて API 応答を生成。
  - 日次再解析では `persist=False` + `flush()` により SQLite 書き込みを1回に集約。
  - GTFS-RT 設定（URL, TripUpdate URL, 間隔, 車両マーカー色）のデータセット別保持。
  - GTFS 削除 (`delete_gtfs`) によるデータとアクティブ状態の整合性維持。
- **リアルタイム車両位置 (`app/rt.py`)**:
  - `httpx.AsyncClient` による非同期 HTTP 取得（タイムアウト 8 秒）。
  - gzip 展開対応、Protocol Buffers 解析。生データ・展開後データの双方に 25MB 上限を適用。
  - 緯度経度の妥当性・有限値検証。
  - 静的 GTFS の `trip_to_route` マップを用いた `route_id` 補完。
  - Trip Updates による停留所別遅延の取得。TripUpdate 取得に失敗しても車両位置は継続表示。
  - 通信状態、最終成功日時、連続エラー回数、直近 5 件のエラー履歴保持。

### 2.2 フロントエンド (`static/`)

- **地図基盤**: MapLibre GL JS 4.7.1 + OpenFreeMap スタイル。
- **路線・停留所・連結線レイヤー**:
  - 路線ごとの個別表示 ON/OFF、往復路線統合とカラー選択。
  - 停留所連結線の全便 / 今日運行便絞り込み、線幅変更（1〜20）。
  - 今日運行便のない停留所アイコンの非表示トグル。
  - 長距離便（高速バス等）の最大停留所間隔しきい値設定と、連結線・通過停留所・車両の非表示フィルタ（路線 ID 完全一致）。
  - 車両は MapLibre の circle / symbol / arrow レイヤーに一本化し、DOM マーカーとの二重描画を廃止。
  - GTFS-RT の 10 秒ポーリングでは車両フィルタのみを再適用し、全路線の再マージを回避。
- **検索 & インタラクション**:
  - 路線一覧インクリメンタル検索。
  - 停留所名・IDインクリメンタル検索（最大 30 件、ズーム & ポップアップ自動表示）。
  - 同一地点の複数事業者停留所統合ポップアップ。
  - 車両ポップアップ（速度、方位、系統、遅延）。
- **UI 管理 & その他**:
  - GTFS-RT / データセット個別設定モーダル。
  - 地図キャンバス PNG エクスポート。
  - 表示設定・カメラ位置の localStorage 永続化。
  - レイヤー切替レンダリング性能計測 (`performance-monitor.js`)。

---

## 3. テストと検証環境

| テストファイル | 実行方式 | 内容 | 状態 |
|---|---|---|---|
| `tests/test_gtfs.py` | `pytest` | 非運行日路線の形状保持、shapes なし時の連結線との重複回避、shape 共有、出発時刻フォールバック、ループ路線の時刻 | 正常パス |
| `tests/test_storage.py` | `pytest` | 名前空間付与、キャッシュ無効化、`persist=False` + `flush()`、軽量アクセサ | 正常パス |
| `tests/test_rt.py` | `pytest` | gzip 展開・protobuf パース・TripUpdate 遅延・TripUpdate 失敗時の車両継続・サイズ上限 | 正常パス |
| `tests/test_vehicle_route_ids.py` | `pytest` | 車両 route_id の名前空間プレフィックス整合性テスト | 正常パス |
| `tests/test_route_merge.py` | `pytest` | 往復路線統合判定ロジック検証（`tests/fixtures/route_merge_testcases.json`） | 正常パス |
| `tests/test_stop_search.html` | ブラウザ | 停留所検索の入力・フィルタリング・DOM描画の独立検証 | 動作確認用 |
| `scripts/gtfs_perf.py` | Python スクリプト | GTFS ZIP 解析速度と生成件数のプロファイリング | 稼働中 |
| `scripts/rt_validate.py` | Python スクリプト | 外部 GTFS-RT URL と静的データの突合検証 | 稼働中 |

---

## 4. 技術的課題と検討事項

### 4.1 ストレージとメモリ管理
- **課題**: 現在の SQLite 保存方式は `blobs` テーブルに JSON 文字列全体を保存する Key-Value 方式です。
- **影響**: GTFS データセット数やデータ容量（stop_times が数十万件規模）が増加すると、JSON シリアライズ／デシリアライズ時のメモリおよび I/O 負荷が高くなります。
- **対策案**:
  - 大規模データセット向けにテーブルを正規化（`stops`, `routes`, `shapes` など）するか、データセット単位のファイルキャッシュ分離を検討。

### 4.2 路線統合アルゴリズムの精度
- **課題**: 往復路線の統合は `route_short_name` および `route_long_name` のターミナル文字列解析、ならびに幾何学的中心線の近似補間に依存しています。
- **影響**: 環状線、ラケット型路線、往路と復路で経由地が大幅に異なる路線では中心線が道路から外れる場合があります。
- **対策案**:
  - 将来的なマップマッチングアルゴリズムの導入、またはユーザーによる往復ペアの手動指定・修正機能の検討。

### 4.3 GTFS-RT の対応範囲
- **現状**: Vehicle Positions（車両位置）と Trip Updates（停留所別遅延）に対応。TripUpdate は補助情報として扱い、取得失敗時も車両位置表示を継続します。
- **課題**: Service Alerts（運休・迂回情報）には未対応です。
- **対策案**: Service Alerts の取得・地図/ポップアップへの反映を検討。

---

## 5. ロードマップ

```mermaid
flowchart LR
    Phase1["完了: コア機能\n・GTFS解析/GeoJSON\n・GTFS-RTポーリング\n・MapLibre可視化"] --> Phase2["完了: 複数GTFS & UI強化\n・複数データセット管理\n・停留所検索\n・長距離便フィルタ\n・往復統合"]
    Phase2 --> Phase3["進行中: 品質・運用強化\n・ドキュメント体系化\n・テストカバレッジ拡充\n・大規模データ性能測定"]
    Phase3 --> Phase4["将来構想\n・Service Alerts対応\n・テーブル正規化DB\n・路線編集/手動ペアリング"]
```

### 直近の優先タスク
1. **テストカバレッジの拡充**: FastAPI エンドポイント（`/upload`, `/gtfs_list`, `/gtfs/active`, `/gtfs/delete`）の統合テスト追加。
2. **大規模 GTFS 性能検証**: 大規模 GTFS データ（全国規模や主要都市圏）での解析時間とブラウザ描画フレームレートの測定。
3. **フロントエンド自動テスト**: 往復統合・長距離フィルタなど `static/app.js` のロジックを Node.js で直接検証できる構成への移行。

