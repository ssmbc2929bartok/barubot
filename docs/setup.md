# ばるぼっと 本番の準備の手順

本人が手で行う設定を、上から順に書いています。`[]` の部分は自分の値に置き換えます。
コマンドは手元の Mac のターミナルで打ちます。最初に「0. 始める前に」で gcloud を用意します。

ここに出てくる値の一覧(先に決めておくと楽です)

| 値 | 例・決め方 |
|---|---|
| `[GCP_PROJECT_ID]` | Google Cloud のプロジェクト ID |
| `[GCP_REGION]` | `asia-northeast1`(東京) |
| `[BUCKET]` | 非公開バケットの名前(世界で一意。例:`[GCP_PROJECT_ID]-barubot-private`) |
| `[GITHUB_REPOSITORY]` | このリポジトリ(`[持ち主]/[リポジトリ名]`) |

---

## 0. 始める前に

### 0-1. Google Cloud のアカウントと支払い

[Google Cloud Console](https://console.cloud.google.com/) を開き、次の2つを済ませます。課金に関わる操作なので、画面から自分で行います。

1. 利用規約に同意する
2. 請求先アカウント(支払い用のクレジットカード)を作る。「お支払い」→「請求先アカウントを管理」から作れる

### 0-2. gcloud(Google Cloud のコマンド)

入っていなければ入れます(Homebrew の場合)。

```bash
brew install --cask gcloud-cli
```

入ったか確かめます(版が出れば入っています)。

```bash
gcloud --version
```

ログインします(ブラウザが開くので、0-1 のアカウントで許可します)。

```bash
gcloud auth login
```

ログインできたか確かめます(自分のアカウントに `*` がつきます)。

```bash
gcloud auth list
```

手元の barubot のコマンドが Google Cloud を読み書きするための認証は、プロジェクトを作ったあとの 5. で行います。

### 0-3. 時間がかかるものを先に頼む

次の2つは、頼んでから返ってくるまで時間がかかります。ほかの準備より先に頼んでおきます。

**X のデータアーカイブ(過去投稿の材料)**

**本アカウント**(ばるぼっとではない方)で、パソコンのブラウザから申し込みます。

1. X の左のメニューの「もっと見る」→「設定とプライバシー」→「アカウント」を開く(英語の画面では More → Settings and privacy → Your account)
2. 「データのアーカイブをダウンロード」(Download an archive of your data)を開き、パスワードを入れて確認する
3. 登録してあるメールか電話番号に届いたコードを入れて、本人確認をする
4. 「アーカイブをリクエスト」(Request data)を押す

用意ができるとメールかアプリの通知が届きます(数日かかることがあります)。申し込む前に、X に登録したメールアドレスが確認済みになっているかを見ておきます。届いたら、申し込んだときと同じブラウザで X にログインしたまま、zip をダウンロードします。

アーカイブには、ダイレクトメッセージやアドレス帳も入っています。zip はリポジトリの `private/` に置きます(`private/` は git に入りません)。ほかの場所に置く場合も、リポジトリのほかのフォルダには置きません。

**X への問い合わせ(P-01・P-02)**

2-2 の P-01・P-02 は、X の返事を待つ必要があります。2-1 で開発者アプリを作ったら、すぐに問い合わせます。

---

## 1. Google Cloud

### 1-1. プロジェクトと API

```bash
gcloud projects create [GCP_PROJECT_ID]
gcloud config set project [GCP_PROJECT_ID]
```

請求先アカウントをプロジェクトにつなぎます(Console の「お支払い」から)。そのあと、使う API を有効にします。

```bash
gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com firestore.googleapis.com storage.googleapis.com secretmanager.googleapis.com cloudtasks.googleapis.com cloudscheduler.googleapis.com iam.googleapis.com
```

### 1-2. Firestore

ネイティブモード、東京で作ります。

```bash
gcloud firestore databases create --location=asia-northeast1 --type=firestore-native
```

返信の記録(`replyLogs`)を90日で消す設定(TTL)をかけます。

```bash
gcloud firestore fields ttls update expireAt --collection-group=replyLogs --enable-ttl
```

ベクトル検索の索引を3つ作ります(1024次元。距離の種類(コサイン)は検索のときにコードが指定します)。

```bash
gcloud firestore indexes composite create --collection-group=pastPosts --query-scope=COLLECTION --field-config=field-path=embedding,vector-config='{"dimension":"1024","flat":"{}"}'
```

```bash
gcloud firestore indexes composite create --collection-group=blogChunks --query-scope=COLLECTION --field-config=field-path=embedding,vector-config='{"dimension":"1024","flat":"{}"}'
```

```bash
gcloud firestore indexes composite create --collection-group=answers --query-scope=COLLECTION --field-config=field-path=embedding,vector-config='{"dimension":"1024","flat":"{}"}'
```

最新ポストを読むための複合索引(`source` と `postedAt` の新しい順)も作ります。

```bash
gcloud firestore indexes composite create --collection-group=pastPosts --query-scope=COLLECTION --field-config=field-path=source,order=ascending --field-config=field-path=postedAt,order=descending
```

索引ができるまで数分かかります。`gcloud firestore indexes composite list` で `READY` になったか確かめます。

### 1-3. 非公開バケット

```bash
gcloud storage buckets create gs://[BUCKET] --location=asia-northeast1 --uniform-bucket-level-access --public-access-prevention
```

### 1-4. Artifact Registry

```bash
gcloud artifacts repositories create barubot --repository-format=docker --location=asia-northeast1
```

古いイメージがたまり続けないよう、新しい5つだけ残す設定をおすすめします(Console の Artifact Registry →リポジトリ→「クリーンアップ ポリシー」)。

### 1-5. サービスアカウント2つと権限

| アカウント | 使いみち |
|---|---|
| `barubot-runtime` | 本番の4つのサービスが動くときのアカウント |
| `barubot-invoker` | Cloud Tasks・Cloud Scheduler がサービスを呼ぶときに名乗るアカウント |

```bash
gcloud iam service-accounts create barubot-runtime --display-name="ばるぼっと 本番"
```

```bash
gcloud iam service-accounts create barubot-invoker --display-name="ばるぼっと 呼び出し"
```

`barubot-runtime` に、Firestore・秘密情報・Cloud Tasks・ログの権限をつけます。

```bash
for role in roles/datastore.user roles/secretmanager.secretAccessor roles/cloudtasks.enqueuer roles/logging.logWriter; do gcloud projects add-iam-policy-binding [GCP_PROJECT_ID] --member=serviceAccount:barubot-runtime@[GCP_PROJECT_ID].iam.gserviceaccount.com --role=$role; done
```

非公開バケットの読み書きは、このバケットだけに許します。

```bash
gcloud storage buckets add-iam-policy-binding gs://[BUCKET] --member=serviceAccount:barubot-runtime@[GCP_PROJECT_ID].iam.gserviceaccount.com --role=roles/storage.objectAdmin
```

receiver が Cloud Tasks に積むとき、タスクに `barubot-invoker` を名乗らせるので、その許可をつけます。

```bash
gcloud iam service-accounts add-iam-policy-binding barubot-invoker@[GCP_PROJECT_ID].iam.gserviceaccount.com --member=serviceAccount:barubot-runtime@[GCP_PROJECT_ID].iam.gserviceaccount.com --role=roles/iam.serviceAccountUser
```

各サービスを呼ぶ権限(`roles/run.invoker`)は、`barubot deploy` がサービスごとにつけます。

### 1-6. 秘密情報(Secret Manager)

本番に入れる秘密情報は6つです。名前は環境変数と同じにします。

| 名前 | 中身 |
|---|---|
| `X_CLIENT_ID` | X の開発者アプリの OAuth 2.0 の Client ID |
| `X_CLIENT_SECRET` | X の開発者アプリの OAuth 2.0 の Client Secret |
| `ANTHROPIC_API_KEY` | Claude の API キー(ばるぼっと専用のものを作る) |
| `ANTHROPIC_ADMIN_API_KEY` | Claude の Admin API キー |
| `VOYAGE_API_KEY` | Voyage AI のキー |
| `GITHUB_TOKEN` | 自動コミット用のトークン(3. で作る) |

1つずつ作ります。コマンドを打ったあと値を貼りつけ、改行せずに Ctrl-D を2回押します(シェルの履歴に値が残りません)。

```bash
gcloud secrets create X_CLIENT_ID --replication-policy=automatic --data-file=-
```

残りの5つも、名前を変えて同じように作ります。値を変えるときは `gcloud secrets versions add [名前] --data-file=-` です。

秘密ではない値(ユーザー ID、バケット名など)は、`barubot deploy` が `private/.env` から読んで環境変数として渡します。

### 1-7. Cloud Tasks のキュー

試行6回(最初の1回を含む)、間隔は60秒で一定にします。

```bash
gcloud tasks queues create barubot-reply --location=asia-northeast1 --max-attempts=6 --min-backoff=60s --max-backoff=60s --max-doublings=0
```

Cloud Scheduler のジョブ4つは、`barubot deploy` が `config.toml` に合わせて作ります。

---

## 2. X

### 2-1. 開発者アプリ

1. ばるぼっとのアカウントで X の Developer Console に入り、アプリを作る。種類は Automated App / Bot
2. ばるぼっとのプロフィールに「自動化されたアカウント」のラベルをつけ、管理するアカウントとして本アカウントを指定する
3. User authentication settings で OAuth 2.0 を有効にし、種類は Confidential client(Web App, Automated App or Bot)にする
4. Callback URL に、次をそのまま登録する(`barubot x-login` が待ち受ける場所。ポートはコードの定数で 8765)

   ```text
   http://127.0.0.1:8765/callback
   ```

5. 次の3つを控える:OAuth 2.0 の Client ID、Client Secret、App-only の Bearer トークン
6. ばるぼっとと本アカウントのユーザー ID を控える

### 2-2. 本番に出す前に X に確かめること

| 番号 | 確かめること | 決まったら |
|---|---|---|
| P-01 | 自動アカウントから本アカウントへ先にメンションしてよいか | 可なら `config.toml` の `call.mention` を `true` にする。不可なら `false` のまま |
| P-02 | AI が生成した返信の事前承認を申請し、往復してよいかを確かめる | 承認が出るまで本番に出さない。往復が不可なら相談し直す |
| P-03 | ばるぼっとのポストへの、本文に @ のないリプライに、API で返信できるか(従量課金の制限) | 下の 6. の x-webhook のあとに、本アカウントからばるぼっとのポストへ @ なしでリプライし、返信が来るかを確かめる。弾かれたら(X が 400・403 を返して諦める)、必ず返信する決まり(CR-07)を相談し直す |

P-01・P-02 の回答がそろうまで、本番には出しません(設計書 12.)。

### 2-3. 認可と Webhook

`barubot x-login` と `barubot x-webhook` は、6. の順番の中で打ちます。

---

## 3. GitHub

本番は、自動追加した NG話題・決まりごとを main に直接コミットします。そのためのトークンを作ります。

1. GitHub の Settings → Developer settings → Fine-grained personal access tokens → Generate new token
2. Repository access は Only select repositories で、このリポジトリだけを選ぶ
3. Permissions は Contents を Read and write にする(ほかは付けない)
4. できたトークンを Secret Manager の `GITHUB_TOKEN` に入れる

---

## 4. Claude と Voyage AI

### 4-1. Claude

1. Claude Console で、ばるぼっと専用の API キーを作る(ほかのアプリと分けると、使用額をこのキーの分だけで数えられる)
2. そのキーの ID(`apikey_` で始まる)を Console のキーの一覧で控え、`private/.env` の `ANTHROPIC_API_KEY_ID` に入れる
3. Admin API キーを作る(組織の管理者だけが作れる)
4. API キーと Admin API キーを Secret Manager に入れる

### 4-2. Voyage AI(埋め込み)

過去投稿・ブログ・回答集の埋め込みに使います(モデルは `voyage-4-large`)。

1. [Voyage AI のダッシュボード](https://dashboard.voyageai.com/organization/api-keys)にログインし、「API keys」の「Create new secret key」でキーを作る
2. 請求のページ(Billing)で支払い方法を登録する。登録しないと、速度の上限が最も低い段階のままになり、取り込みが遅くなる。登録しても、無料の分(`voyage-4-large` は最初の2億トークン)はそのまま使える
3. キーを `private/.env` の `VOYAGE_API_KEY` と、Secret Manager の `VOYAGE_API_KEY` に入れる

料金は、無料の分を超えると100万トークンあたり $0.12 です(2026-12-31 に公式の料金ページで確認)。

---

## 5. 手元

1. `.env.example` を `private/.env` に写し、値を入れる

   ```bash
   cp .env.example private/.env
   ```

2. 手元のコマンドが Google Cloud を読み書きできるようにする

   ```bash
   gcloud auth application-default login
   ```

3. `EDITOR` を決める(init・learn・check で使う。例:`export EDITOR="code --wait"` を `~/.zshrc` に書く)

`BARUBOT_INVOKER_SA` には `barubot-invoker@[GCP_PROJECT_ID].iam.gserviceaccount.com` を入れます。`BARUBOT_REPLIER_URL` と `BARUBOT_AUDIENCE` は空のままでかまいません(`barubot deploy` が URL を調べて渡します)。

---

## 6. 本番に出すまでの順番

| 順 | コマンド | やること |
|---|---|---|
| 1 | `barubot import-archive private/[zipの名前]` | X のデータアーカイブ(0-3 で申し込んだもの)から過去投稿を取り込む |
| 2 | `barubot upload` | アーカイブの原本を非公開バケットに上げる |
| 3 | `barubot import-blog` | ブログの全記事を取り込む(先に `config.toml` の `blog.base_url` を書き換える) |
| 4 | `barubot init` | 回答集を300件そろえる(途中でやめても続きから) |
| 5 | `barubot summary redo` | 初回の要約を作る |
| 6 | `barubot summary show` → `barubot summary approve` | 読んで OK を出す |
| 7 | `barubot check` | ローカル検査。合格するまで learn・add-situations と繰り返す |
| 8 | `barubot x-login` | ばるぼっととして X に認可する(ブラウザが開く) |
| 9 | `git push` | 手元の変更をすべてコミットして main に上げる(deploy はコミットしていない変更があると止まる) |
| 10 | `barubot deploy` | 4つのサービスと定時ジョブを上げる |
| 11 | `barubot x-webhook [receiver の URL]` | Webhook を登録し、メンション・リプライを購読する。receiver の URL は deploy の表示にある |
| 12 | P-03 の確かめ | 本アカウントからばるぼっとのポストへ @ なしでリプライし、返信が来るか確かめる |

本番に出す前の条件(どれか欠けたら出さない)

- 回答集が300件そろっている(deploy が確かめる)
- いちばん新しいローカル検査が合格している(deploy が確かめる)
- P-01・P-02 の X の回答がそろっている
- P-03 を実機で確かめた

---

## 7. 動かし始めたあと

| したいこと | コマンド |
|---|---|
| 状態を見る | `barubot status` |
| 止める・再開する | `barubot stop`(急ぐときは `--yes`)/ `barubot resume` |
| 停止を求めた相手を解除する | `barubot unblock [@名]` |
| 要約を添える確率を変える | `barubot summary-rate [0〜1]` |
| 設定やデータを直して上げ直す | `git pull` → 直してコミット・push → `barubot deploy`(1つだけなら `barubot deploy receiver` など) |
| X の認証が切れた(status に出る) | `barubot x-login` |

本番は自動追加の分を main にコミットするので、deploy の前にはいつも `git pull` します(手元が古いと deploy が止まります)。

### 最新ポストの取得の課金(本番前の実測。設計書 12.)

結果が0件の読み取りに課金されるかを確かめます。

1. 本番を動かし、本アカウントで投稿しない時間帯を数時間つくる
2. その間の `barubot-fetch-posts` の実行回数を Cloud Scheduler の実行履歴で数える
3. X の Developer Console の使用量(読み取りの件数)が、その間に増えたかを見る
4. 増えていれば0件でも課金されている。`config.toml` の `latest_posts.fetch_interval_minutes` を見直して deploy する
