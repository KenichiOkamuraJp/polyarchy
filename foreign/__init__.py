"""
海外政策文書DB（foreign）＝外国政府・国際機関（EU を含む）が発行した政策文書の検索（読み取り専用・公開データのみ）。

政策主張DB（recommendations＝日本の主体の主張文書）・審議会議事録DB（deliberations＝日本の会議体の過程文書）とは
別のサービス（別のコレクション・別の Qdrant・別のプロセス）。ほかのサービスのソースは読まない＝共有は共通契約
（polyarchy_common）と検索の部品（polyarchy_retrieval）だけ。設計＝docs/海外政策文書DB_開発計画.md。
"""
