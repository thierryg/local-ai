# Classical machine learning algorithms: a practical guide

| | |
|---|---|
| Scope | Seventeen machine learning algorithms, from linear regression to Transformers: intuition, key formula, training, hyperparameters, assumptions, strengths, limits, metric, a short code example each; the concepts they share (bias-variance, regularization, cross-validation, metrics); how they relate to LLMs; how to run them next to this project |
| Audience | Technical readers who know what a model is ([ai-fundamentals.md](ai-fundamentals.md)) and want to choose or understand a "classical" algorithm |
| Checked | 2026-12-16 (formulas checked against the scikit-learn user guide and the original papers listed in [Sources](#sources); points that could not be verified are marked **(unverified)**) |
| Related | [ai-fundamentals.md](ai-fundamentals.md) · [llm-anatomy.md](llm-anatomy.md) · [training-and-fine-tuning.md](training-and-fine-tuning.md) · [glossary.md](glossary.md) |

## 1. How to read this chapter

[ai-fundamentals.md §1–2](ai-fundamentals.md#1-ai-machine-learning-deep-learning-generative-ai)
explains the difference between AI, machine learning and deep learning, and the learning
paradigms (supervised, unsupervised, self-supervised, reinforcement).
[ai-fundamentals.md §4](ai-fundamentals.md#4-how-a-neural-network-learns) explains gradient
descent and backpropagation. This chapter does not repeat them: it goes one level down, to the
individual algorithms a data scientist picks from.

Notation used in every formula block (plain text, no LaTeX):

| Symbol | Meaning |
|---|---|
| `x = (x1, ..., xp)` | One example with `p` features (input variables) |
| `y` | The target: a number (regression) or a class (classification) |
| `y_hat` | The model's prediction |
| `n` | Number of training examples |
| `b0, b1, ...` / `w`, `b` | Learned coefficients (weights) and intercept (bias) |
| `‖v‖` | Euclidean length of a vector, `sqrt(v1^2 + ... + vp^2)` |
| `e^z`, `log` | Exponential and natural logarithm |

The algorithms fall into four families:

```mermaid
flowchart TB
    ML["Machine learning algorithms"]
    ML --> SUP["Supervised<br/>(labeled examples)"]
    ML --> UNS["Unsupervised<br/>(no labels)"]
    ML --> DR["Dimensionality reduction"]
    ML --> DL["Deep learning<br/>(neural networks, usually supervised<br/>or self-supervised)"]
    SUP --> S1["Linear regression, logistic regression"]
    SUP --> S2["Decision tree, random forest,<br/>gradient boosting"]
    SUP --> S3["SVM, k-NN, Naive Bayes"]
    UNS --> U1["K-means, hierarchical clustering, DBSCAN"]
    DR --> D1["PCA (also: autoencoders, t-SNE, UMAP)"]
    DL --> N1["MLP, CNN, RNN/LSTM/GRU,<br/>Transformer, autoencoder"]
```

"Classical" in this chapter means "not a large pretrained model": the first eleven algorithms
are trained from scratch on your own table of data in seconds to minutes on a CPU. The deep
learning ones are included because the cheat sheet this chapter was built from lists them, and
because they are the bridge to the LLMs this project serves.

## 2. Master comparison table

| Algorithm | Type | Best use case | Key formula / logic | Assumptions | Pros | Cons | When not to use | Example |
|---|---|---|---|---|---|---|---|---|
| [Linear regression](#5-linear-regression) | Supervised, regression | Predict a number from a few features, explain effects | `y = b0 + b1*x1 + ... + bp*xp`, minimize squared error | Linear relation, independent errors, constant error variance, little multicollinearity | Fast, interpretable, closed-form solution | Underfits non-linear data, sensitive to outliers | Strongly non-linear relations, many interacting features | House price from area and rooms |
| [Logistic regression](#6-logistic-regression) | Supervised, classification | Probability of a binary outcome, baseline classifier | `P = 1 / (1 + e^-(b0 + b1*x1 + ...))`, minimize log loss | Log-odds linear in the features, independent examples | Calibrated-ish probabilities, interpretable odds ratios | Linear decision boundary | Complex non-linear boundaries without feature engineering | Churn yes/no |
| [Decision tree](#7-decision-tree) | Supervised, both | Explainable rules, mixed feature types | Recursive splits that minimize Gini impurity or entropy (classification) or MSE (regression) | None on distributions | Readable, no scaling needed, handles interactions | Overfits, unstable (small data change, different tree) | When accuracy matters more than one readable tree | Loan approval rules |
| [Random forest](#8-random-forest) | Supervised, both | Strong default on tabular data | Many deep trees on bootstrap samples with random feature subsets, average their predictions | Examples roughly independent | Robust, little tuning, out-of-bag estimate | Larger and slower than one tree, less interpretable | Very high-dimensional sparse data (text), extrapolation | Credit risk score |
| [Gradient boosting](#9-gradient-boosting-xgboost-lightgbm-catboost) | Supervised, both | Best accuracy on tabular data | `F_m = F_(m-1) + lr * h_m`, each tree `h_m` fits the negative gradient of the loss | Same as trees | State of the art on tables, handles missing values (HistGB, XGBoost, LightGBM) | Many hyperparameters, can overfit, sequential training | Tiny datasets, images/text/audio (use deep learning) | Fraud detection, ranking |
| [SVM](#10-support-vector-machine-svm) | Supervised, both | Medium-size data, clear margin, high dimension | Maximize the margin `2 / ‖w‖`, kernel `K(x, x')` replaces dot products | Scaled features, a suitable kernel | Effective in high dimension, kernels give non-linear boundaries | Training at least quadratic in `n`, no native probabilities | More than about 100k examples (kernel SVM), noisy overlapping classes | Text or gene-expression classification |
| [k-NN](#11-k-nearest-neighbors-k-nn) | Supervised, both | Small data, similarity search | Majority vote (or mean) of the `k` closest training points | Distance is meaningful, features scaled | No training, simple, any boundary shape | Slow prediction, curse of dimensionality | Many features, large `n` without an index | Recommendation "users like you" |
| [Naive Bayes](#12-naive-bayes) | Supervised, classification | Text classification, very fast baseline | `P(y given x) ∝ P(y) * Π P(xj given y)` | Features **conditionally independent given the class** | Very fast, works with little data, high dimension | Poor probability calibration, independence rarely true | When feature interactions decide the class | Spam filter |
| [K-means](#13-k-means) | Unsupervised, clustering | Compact, similar-size groups | Minimize `Σ ‖x - μ(cluster of x)‖^2` | Spherical clusters of similar size, `k` known | Simple, fast, scales | Must choose `k`, local minima, sensitive to scale and outliers | Elongated or nested clusters, varying density | Customer segmentation |
| [Hierarchical clustering](#14-hierarchical-clustering) | Unsupervised, clustering | Explore structure at several scales | Repeatedly merge the two closest clusters (linkage), draw a dendrogram | A meaningful distance and linkage | No `k` needed upfront, dendrogram is explanatory | `O(n^2)` memory or worse, merges are final | More than a few tens of thousands of points | Taxonomy of documents or species |
| [DBSCAN](#15-dbscan) | Unsupervised, clustering | Arbitrary shapes, outliers | Core points have at least `minPts` neighbors within `eps`, clusters are density-connected | Clusters of similar density | Finds any shape, labels noise, no `k` | Sensitive to `eps`, fails with varying density, weak in high dimension | Clusters of very different densities, high-dimensional data | GPS hot spots, anomaly detection |
| [PCA](#16-principal-component-analysis-pca) | Dimensionality reduction | Compress, denoise, visualize | Eigenvectors of the covariance matrix, sorted by eigenvalue (variance) | Linear structure, variance = information | Fast, decorrelates, explained variance is measurable | Linear only, components hard to interpret | Non-linear manifolds, when variance is not signal | Reduce 300 sensor features to 10 |
| [Neural network (MLP)](#17-neural-network-multilayer-perceptron-mlp) | Supervised (mostly) | Non-linear functions on fixed-size vectors | `h = f(W*x + b)` layers, trained by backpropagation | Enough data, scaled inputs | Universal approximator | Needs data and tuning, black box | Small tabular data (trees usually win) | Classify embeddings |
| [CNN](#18-convolutional-neural-network-cnn) | Supervised (deep learning) | Images, spectrograms, grids | Shared convolution filters + pooling | Local patterns, translation invariance | Parameter-efficient, state of the art for many vision tasks | Data- and compute-hungry | Tabular data, long-range dependencies only | Defect detection on photos |
| [RNN / LSTM / GRU](#19-recurrent-neural-networks-rnn-lstm-gru) | Supervised (deep learning) | Sequences, streaming signals | `h_t = f(W*x_t + U*h_(t-1) + b)`, gates in LSTM/GRU | Order matters, state summarizes the past | Constant memory per step, natural for streams | Sequential (slow) training, long-range memory still limited | Long text (Transformers win) | Sensor time-series forecasting |
| [Transformer](#20-transformer-bert-gpt) | Self-supervised then supervised (deep learning) | Language, code, most modalities at scale | `Attention(Q, K, V) = softmax(Q*K^T / sqrt(d_k)) * V` | Lots of data and compute | Parallel training, long-range context, scales | Cost quadratic in sequence length, very data-hungry | Small tabular problems | BERT for classification, GPT for chat |
| [Autoencoder](#21-autoencoder) | Unsupervised / self-supervised | Compression, denoising, anomaly detection | `x' = decoder(encoder(x))`, minimize `‖x - x'‖^2` | Normal data is reconstructible through a bottleneck | Non-linear compression, no labels | Can learn the identity, needs tuning | When PCA is enough, when labels exist for the actual task | Detect abnormal machine vibrations |

## 3. Which algorithm? A decision flowchart

The chart encodes common practice, not a law. Always compare against a simple baseline
(the mean, the majority class, a logistic or linear regression) with cross-validation (§4.4).

```mermaid
flowchart TB
    START(["What is your data and goal?"]) --> DT{"Unstructured data?<br/>(images, audio, free text)"}
    DT -->|"yes"| PRE["Use a pretrained deep model:<br/>CNN or vision Transformer for images,<br/>Transformer embeddings for text"]
    DT -->|"no, a table"| LAB{"Do you have labels?"}
    LAB -->|"no"| GOAL{"Goal?"}
    GOAL -->|"fewer dimensions,<br/>visualization"| PCAN["PCA (linear)<br/>then UMAP or t-SNE to plot"]
    GOAL -->|"groups"| SHAPE{"Know k and expect<br/>round clusters?"}
    SHAPE -->|"yes"| KM["K-means"]
    SHAPE -->|"no, odd shapes<br/>or noise"| DB["DBSCAN or HDBSCAN"]
    SHAPE -->|"want a hierarchy,<br/>small n"| HC["Hierarchical clustering"]
    GOAL -->|"outliers"| AE["DBSCAN noise label,<br/>autoencoder error,<br/>or Isolation Forest"]
    LAB -->|"yes"| TGT{"Target type?"}
    TGT -->|"number"| REG["Start: linear regression (Ridge)<br/>Then: random forest, gradient boosting"]
    TGT -->|"class"| CLS{"Need an explanation<br/>a person can read?"}
    CLS -->|"yes"| EXP["Logistic regression<br/>or a shallow decision tree"]
    CLS -->|"no, accuracy first"| SIZE{"Data size and type?"}
    SIZE -->|"text, word counts"| NB["Naive Bayes or<br/>linear SVM baseline"]
    SIZE -->|"small to medium,<br/>scaled numeric"| SVMK["SVM (RBF) or k-NN"]
    SIZE -->|"any tabular"| GB["Gradient boosting<br/>(HistGradientBoosting, XGBoost,<br/>LightGBM, CatBoost)"]
```

scikit-learn publishes a similar "choosing the right estimator" map in its documentation
([Sources](#sources)).

## 4. Common concepts

### 4.1 Train, validation and test sets

| Set | Used for | Typical share |
|---|---|---|
| **Training** | Fitting the parameters | 60–80% |
| **Validation** | Choosing hyperparameters and the model, early stopping | 10–20% (or replaced by cross-validation) |
| **Test** | One final, unbiased estimate, touched **once** at the end | 10–20% |

Rules: split **before** any preprocessing that learns from data (scaling, imputation,
feature selection), stratify classification splits so each set has the same class
proportions, and split time series **by time** (train on the past, test on the future).
Duplicates or the same customer in both training and test sets inflate scores ("data
leakage").

### 4.2 Bias-variance trade-off

For squared error, the expected error of a model on a new point decomposes into three terms:

```text
expected error = bias^2 + variance + irreducible noise
```

- **Bias**: error from wrong assumptions; a too-simple model (a straight line through a
  curve) misses the pattern. This is **underfitting**.
- **Variance**: error from sensitivity to the particular training sample; a too-flexible model
  (a deep tree) fits noise. This is **overfitting**.
- More complexity lowers bias and raises variance. Ensembles attack one side each: **bagging**
  (random forest) averages high-variance trees to cut variance; **boosting** adds weak,
  high-bias learners to cut bias.

### 4.3 Overfitting and regularization

Regularization adds a penalty on the size of the coefficients to the loss, which trades a
little bias for less variance:

```text
Ridge (L2):        loss = Σ (yi - y_hat_i)^2 + λ * Σ bj^2
Lasso (L1):        loss = Σ (yi - y_hat_i)^2 + λ * Σ |bj|
Elastic net:       loss = Σ (yi - y_hat_i)^2 + λ * (r * Σ |bj| + (1 - r)/2 * Σ bj^2)
```

| Penalty | Effect | When |
|---|---|---|
| **L2 (ridge, weight decay)** | Shrinks all coefficients toward zero, never exactly zero; stabilizes correlated features | Default choice |
| **L1 (lasso)** | Sets some coefficients **exactly** to zero: built-in feature selection | Many features, few expected to matter |
| **Elastic net** | Mix of both | Groups of correlated features |

The intercept is not penalized. In scikit-learn the strength is `alpha` for `Ridge`/`Lasso`
(larger = stronger) but `C` for `SVC`, where `C` is the **inverse** (smaller `C` = stronger
regularization). `LogisticRegression` used `C` too; scikit-learn 1.10 deprecated it in favor
of `alpha = 1/C` (removal planned for 1.14) and selects L1/L2/elastic net with `l1_ratio`.
Older tutorials still show `C=` and `penalty=`. Other forms: tree depth limits and minimum leaf size,
early stopping, dropout in neural networks, and data augmentation.

### 4.4 Cross-validation

**k-fold cross-validation** splits the training data into `k` folds (5 or 10 usually), trains
`k` times on `k - 1` folds and scores on the remaining one, then averages. It uses all data
for both fitting and validation and gives a mean and a spread. Variants: **stratified k-fold**
(classification), **group k-fold** (all rows of one patient or customer stay in the same
fold), **time-series split** (folds move forward in time). Hyperparameter search
(`GridSearchCV`, `RandomizedSearchCV`) runs cross-validation for each candidate; report the
final score on the untouched test set.

```python
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import cross_val_score

model = make_pipeline(StandardScaler(), LogisticRegression())  # scaler refit inside each fold
scores = cross_val_score(model, X_train, y_train, cv=5, scoring="roc_auc")
print(scores.mean(), scores.std())
```

### 4.5 Feature scaling

| Algorithm family | Needs scaling? | Why |
|---|---|---|
| k-NN, K-means, DBSCAN, hierarchical clustering, SVM (RBF) | **Yes** | Distances are dominated by the feature with the largest range |
| PCA | **Yes** (at least centering; standardize when units differ) | Variance depends on units |
| Linear and logistic regression with regularization, neural networks | **Yes** | The penalty and gradient descent treat all coefficients alike |
| Decision tree, random forest, gradient boosting | No | Splits depend only on the order of values |
| Naive Bayes | No (Gaussian NB models each feature separately) | |

`StandardScaler` gives each feature mean 0 and standard deviation 1; `MinMaxScaler` maps to
[0, 1]; `RobustScaler` uses median and interquartile range (outliers). Fit the scaler on the
training data only, ideally inside a `Pipeline` (§4.4) so cross-validation does not leak.

### 4.6 Evaluation metrics

**Regression** (`yi` true, `y_hat_i` predicted, `y_mean` the mean of the true values):

| Metric | Formula | Reading |
|---|---|---|
| **MSE** | `(1/n) * Σ (yi - y_hat_i)^2` | Penalizes large errors heavily; units squared |
| **RMSE** | `sqrt(MSE)` | Same unit as `y` |
| **MAE** | `(1/n) * Σ abs(yi - y_hat_i)` | Robust to outliers; same unit as `y` |
| **R²** | `1 - Σ (yi - y_hat_i)^2 / Σ (yi - y_mean)^2` | Share of variance explained. 1 is perfect, 0 equals predicting the mean, **negative** is worse than the mean |

**Classification** (TP, FP, TN, FN = true/false positives/negatives, from the confusion matrix):

| Metric | Formula | Reading |
|---|---|---|
| **Accuracy** | `(TP + TN) / total` | Misleading on imbalanced data: 99% accuracy by always saying "not fraud" when 1% is fraud |
| **Precision** | `TP / (TP + FP)` | Of the predicted positives, how many are right (cost of false alarms) |
| **Recall** (sensitivity) | `TP / (TP + FN)` | Of the real positives, how many were found (cost of misses) |
| **F1** | `2 * precision * recall / (precision + recall)` | Harmonic mean; one number when both matter |
| **ROC-AUC** | Area under the true-positive-rate vs false-positive-rate curve over all thresholds | Probability that a random positive is scored above a random negative. 0.5 = random, 1 = perfect. Threshold-independent |
| **PR-AUC / average precision** | Area under the precision-recall curve | Prefer over ROC-AUC when positives are rare |
| **Log loss** | `-(1/n) * Σ [yi*log(pi) + (1 - yi)*log(1 - pi)]` | Judges the probabilities themselves |

**Clustering and dimensionality reduction**:

| Metric | Formula | Reading |
|---|---|---|
| **Silhouette score** | Per point: `s = (b - a) / max(a, b)`, `a` = mean distance to its own cluster, `b` = mean distance to the nearest other cluster; averaged over points | From -1 to 1; near 1 = well separated, near 0 = overlapping, negative = probably misassigned. Favors convex clusters |
| **Inertia** (K-means) | `Σ ‖x - μ(cluster of x)‖^2` | Always decreases with `k`; use the "elbow" only as a hint |
| **Adjusted Rand index** | Agreement with known labels, corrected for chance | Only when ground-truth labels exist |
| **Explained variance ratio** (PCA) | `λk / Σ λ` per component | Keep enough components to reach for example 90–95% |
| **Reconstruction error** (PCA, autoencoder) | `‖x - x'‖^2` | Also an anomaly score |

## 5. Linear regression

**Type**: supervised, regression. **Intuition**: draw the straight line (plane, hyperplane)
that passes as close as possible to all the points; each coefficient says how much `y` moves
when one feature moves by one unit, the others held fixed.

```text
y_hat = b0 + b1*x1 + b2*x2 + ... + bp*xp
Ordinary least squares: minimize Σ (yi - y_hat_i)^2
Closed form: b = (X^T X)^-1 X^T y      (X with a column of ones for b0)
```

**Training**: the closed form (computed with a QR or SVD decomposition, not by inverting the
matrix), or gradient descent / SGD for very large data. **Hyperparameters**: none for plain
OLS; `alpha` for Ridge/Lasso (§4.3). **Assumptions** (needed mostly for valid confidence
intervals and p-values): a linear relation, independent errors, constant error variance
(homoscedasticity), approximately normal errors, no perfect multicollinearity.

| | |
|---|---|
| Pros | Instant to train, coefficients are explanations, a strong baseline, extrapolates (for better or worse) |
| Cons | Misses non-linearity and interactions unless you add features (`x^2`, `x1*x2`); outliers pull the line; correlated features make coefficients unstable |
| When not to use | Clearly curved relations, thresholds, many interactions; a bounded target (probabilities, counts: use logistic or Poisson regression) |
| Metric | RMSE, MAE, R² |
| Example | Energy consumption from outdoor temperature and floor area |

```python
from sklearn.linear_model import LinearRegression, Ridge
model = Ridge(alpha=1.0).fit(X_train, y_train)
print(model.intercept_, model.coef_, model.score(X_test, y_test))  # score = R²
```

## 6. Logistic regression

**Type**: supervised, **classification** despite its name. **Intuition**: compute a linear
score, then squash it through the sigmoid into a probability between 0 and 1; predict the
class when the probability exceeds a threshold (0.5 by default, tune it to the cost of errors).

```text
z = b0 + b1*x1 + ... + bp*xp            (the log-odds: log(P / (1 - P)) = z)
P(y = 1 | x) = 1 / (1 + e^-z)
Log loss to minimize: -(1/n) * Σ [yi*log(Pi) + (1 - yi)*log(1 - Pi)]
Multiclass: softmax, P(y = k | x) = e^(zk) / Σj e^(zj)
```

**Training**: no closed form; a convex optimization (L-BFGS, Newton, SAG/SAGA, coordinate
descent) that reaches the global minimum. `e^bj` is an **odds ratio**: the factor by which the
odds are multiplied when `xj` increases by one. **Hyperparameters**: regularization
strength (scikit-learn applies L2 **by default**: `alpha=1.0` since 1.10, equivalent to the
older `C=1.0`), `l1_ratio` (0 = L2, 1 = L1), `class_weight="balanced"` for imbalanced data. **Assumptions**: log-odds linear in the
features, independent examples, little multicollinearity.

| | |
|---|---|
| Pros | Fast, probabilistic output, interpretable, robust baseline, works on millions of sparse features (text) |
| Cons | Linear decision boundary; probabilities degrade with strong regularization or misspecification |
| When not to use | Complex non-linear boundaries that you cannot engineer as features |
| Metric | ROC-AUC, log loss, F1, precision/recall at the chosen threshold |
| Example | Probability that a customer cancels a subscription next month |

```python
from sklearn.linear_model import LogisticRegression
clf = LogisticRegression(alpha=1.0, max_iter=1000).fit(X_train, y_train)  # C=1.0 before 1.10
proba = clf.predict_proba(X_test)[:, 1]
```

## 7. Decision tree

**Type**: supervised, classification and regression. **Intuition**: a flowchart of yes/no
questions on one feature at a time ("income > 40k?"), learned by choosing at each node the
question that best separates the classes.

```mermaid
flowchart TB
    R{"income > 40k?"} -->|"yes"| A{"debt ratio > 0.45?"}
    R -->|"no"| B{"years employed > 3?"}
    A -->|"yes"| L1["Reject<br/>(120 of 150 defaulted)"]
    A -->|"no"| L2["Approve<br/>(910 of 960 repaid)"]
    B -->|"yes"| L3["Approve<br/>(300 of 380 repaid)"]
    B -->|"no"| L4["Reject<br/>(140 of 210 defaulted)"]
```

```text
Gini impurity of a node:  G = 1 - Σk pk^2            (pk = share of class k in the node)
Entropy of a node:        H = -Σk pk * log2(pk)
Information gain of a split = H(parent) - Σchild (n_child / n_parent) * H(child)
Regression trees: choose the split that most reduces the MSE; a leaf predicts its mean
```

A pure node (one class) has `G = 0` and `H = 0`; a 50/50 binary node has `G = 0.5` and
`H = 1` bit. **Training** (CART, the algorithm scikit-learn implements): greedy **recursive
splitting**: for every feature and threshold, compute the weighted impurity of the two
children, keep the best split, repeat in each child until a stopping rule. The greedy choice
is not globally optimal. **Hyperparameters**: `max_depth`, `min_samples_leaf`,
`min_samples_split`, `max_features`, `criterion` (`gini`, `entropy`, `log_loss`),
`ccp_alpha` (cost-complexity pruning). **Assumptions**: none on distributions; axis-aligned
splits approximate diagonal boundaries with staircases.

| | |
|---|---|
| Pros | Readable rules, no scaling, handles numeric and categorical data and interactions, fast predictions |
| Cons | A fully grown tree overfits; high variance (a small change in data changes the tree); cannot extrapolate beyond the training range |
| When not to use | As your final model when accuracy matters: use a forest or boosting, keep one shallow tree to explain |
| Metric | Accuracy, F1 (classification); RMSE (regression) |
| Example | A credit-approval policy an auditor can read |

```python
from sklearn.tree import DecisionTreeClassifier, export_text
tree = DecisionTreeClassifier(max_depth=3, min_samples_leaf=20).fit(X_train, y_train)
print(export_text(tree, feature_names=list(feature_names)))
```

## 8. Random forest

**Type**: supervised, classification and regression (Breiman, 2001). **Intuition**: many
different, overfitted trees make different mistakes; averaging them cancels much of the noise
("wisdom of crowds"). Each tree is made different by two kinds of randomness.

```mermaid
flowchart LR
    D[("Training set")] --> B1["Bootstrap sample 1<br/>(draw n rows with replacement)"]
    D --> B2["Bootstrap sample 2"]
    D --> B3["Bootstrap sample N"]
    B1 --> T1["Tree 1<br/>random feature subset at each split"]
    B2 --> T2["Tree 2"]
    B3 --> T3["Tree N"]
    T1 --> AVG["Average the predictions<br/>(class probabilities or values)"]
    T2 --> AVG
    T3 --> AVG
    AVG --> P["Final prediction"]
```

```text
Bagging: tree_b is trained on a bootstrap sample b (about 63% distinct rows, the rest is "out-of-bag")
Random subspace: each split considers only max_features randomly chosen features
Prediction: y_hat(x) = (1/N) * Σb tree_b(x)   (regression or averaged class probabilities)
```

Breiman's paper describes majority voting; scikit-learn **averages the trees' class
probabilities** instead. The out-of-bag rows give a free validation estimate
(`oob_score=True`). **Hyperparameters**: `n_estimators` (more is better until it plateaus,
it does not overfit by adding trees), `max_features` (scikit-learn default `"sqrt"` for
classification, all features for regression), `max_depth`, `min_samples_leaf`,
`class_weight`. **Assumptions**: as for trees; roughly independent rows.

| | |
|---|---|
| Pros | Strong accuracy with defaults, robust to outliers and irrelevant features, parallel training, feature importances |
| Cons | Large models, slower predictions than one tree; impurity-based importances favor high-cardinality features (prefer permutation importance); no extrapolation |
| When not to use | Very sparse high-dimensional data such as raw text (linear models do better); when the last points of accuracy matter (gradient boosting is usually a bit better) |
| Metric | ROC-AUC, F1, OOB score; RMSE for regression |
| Example | Predicting equipment failure from maintenance records |

```python
from sklearn.ensemble import RandomForestClassifier
rf = RandomForestClassifier(n_estimators=300, oob_score=True, n_jobs=-1, random_state=0)
rf.fit(X_train, y_train)
print(rf.oob_score_)
```

## 9. Gradient boosting (XGBoost, LightGBM, CatBoost)

**Type**: supervised, classification, regression and ranking (Friedman, 2001).
**Intuition**: build trees **one after another**; each new small tree corrects the errors of
the ensemble so far. With squared error, "errors" are literally the residuals; in general
they are the negative gradient of the loss, hence the name.

```mermaid
flowchart LR
    F0["F0 = constant<br/>(mean or log-odds)"] --> R1["Compute residuals<br/>(negative gradients)"]
    R1 --> H1["Fit small tree h1<br/>to the residuals"]
    H1 --> F1["F1 = F0 + lr * h1"]
    F1 --> R2["Residuals of F1"]
    R2 --> H2["Fit tree h2"]
    H2 --> F2["F2 = F1 + lr * h2"]
    F2 --> MORE["... repeat M times<br/>(early stopping on validation)"]
```

```text
F0(x) = argmin_c Σ L(yi, c)
for m = 1..M:
    ri = -dL(yi, F(xi)) / dF(xi)    evaluated at F = F_(m-1)     (pseudo-residuals)
    fit a regression tree h_m to (xi, ri)
    F_m(x) = F_(m-1)(x) + lr * h_m(x)                            (lr = learning rate, "shrinkage")
For squared loss L = (y - F)^2 / 2, ri = yi - F_(m-1)(xi): the ordinary residual.
```

| Implementation | What it adds |
|---|---|
| **scikit-learn `HistGradientBoosting*`** | Histogram-binned features (fast on large `n`), native missing values and categorical support, early stopping |
| **XGBoost** (Chen and Guestrin, 2016) | Second-order (Newton) approximation of the loss, explicit regularization of leaf weights, sparsity-aware splits, GPU training |
| **LightGBM** (Ke et al., 2017) | Histogram bins, **leaf-wise** tree growth, gradient-based one-side sampling (GOSS) and exclusive feature bundling (EFB): very fast |
| **CatBoost** (Prokhorenkova et al., 2018) | **Ordered boosting** and ordered target statistics for categorical features (reduces target leakage), symmetric (oblivious) trees |

**Hyperparameters**: `learning_rate` (0.01–0.3) and number of trees (trade off: smaller rate,
more trees; use early stopping), tree size (`max_depth` 3–8 or `num_leaves`/`max_leaf_nodes`),
`min_child_samples`/`min_samples_leaf`, row and column subsampling, L1/L2 on leaf weights.
**Assumptions**: as for trees.

| | |
|---|---|
| Pros | Usually the most accurate method on tabular data (Grinsztajn et al., 2022 benchmark); handles mixed types, missing values, non-linearity and interactions |
| Cons | Many interacting hyperparameters; sequential (each tree depends on the previous ones); overfits if run too long; no extrapolation |
| When not to use | Very small datasets (use a regularized linear model); images, audio, free text (use deep learning or embeddings + a simple head) |
| Metric | ROC-AUC, log loss, RMSE, NDCG for ranking |
| Example | Card-fraud scoring, click-through prediction, search ranking |

```python
from sklearn.ensemble import HistGradientBoostingClassifier
gb = HistGradientBoostingClassifier(learning_rate=0.05, max_iter=1000,
                                    early_stopping=True, random_state=0)
gb.fit(X_train, y_train)          # NaN values are allowed in X
```

## 10. Support vector machine (SVM)

**Type**: supervised, classification (SVC) and regression (SVR). **Intuition**: among all the
lines that separate two classes, choose the one with the **widest margin** (empty band) between
them. Only the points on or inside the margin, the **support vectors**, define it.

```text
Decision function: f(x) = sign(w·x + b)
Margin width = 2 / ‖w‖  ⇒  maximize the margin = minimize ‖w‖^2 / 2
Soft margin (Cortes and Vapnik, 1995):
    minimize  ‖w‖^2 / 2 + C * Σ ξi
    subject to yi * (w·xi + b) >= 1 - ξi,  ξi >= 0      (yi in {-1, +1})
Dual / kernel form: f(x) = sign(Σi αi * yi * K(xi, x) + b),  αi > 0 only for support vectors
RBF kernel: K(x, x') = e^(-γ * ‖x - x'‖^2)
```

**The kernel trick**: the dual problem only uses dot products between examples. Replacing
`xi·xj` by a kernel `K(xi, xj) = φ(xi)·φ(xj)` is equivalent to working in a (possibly
infinite-dimensional) feature space `φ` **without ever computing `φ`**, so a linear separator
there is a curved boundary in the original space. The trick predates the soft-margin paper
(Boser, Guyon and Vapnik, 1992). **Training**: a convex quadratic program (SMO, as in LIBSVM);
the global optimum is found. **Hyperparameters**: `C` (small = wider, softer margin, more
regularization), `kernel` (`linear`, `rbf`, `poly`), `gamma` for RBF (large = wiggly boundary).
Tune `C` and `gamma` together on a log grid. **Assumptions**: scaled features (§4.5).

| | |
|---|---|
| Pros | Effective in high dimension (even `p > n`), memory-efficient prediction (support vectors only), flexible via kernels, convex training |
| Cons | Kernel SVM fit time grows at least quadratically with `n`; no native probabilities (wrap it in `CalibratedClassifierCV(SVC(), ensemble=False)`; the older `SVC(probability=True)`, Platt scaling with internal cross-validation, is deprecated since scikit-learn 1.9); sensitive to `C`/`gamma` |
| When not to use | More than about 10^5 examples with a non-linear kernel (use `LinearSVC`, SGD or gradient boosting); heavily overlapping classes |
| Metric | Accuracy, F1, ROC-AUC (on `decision_function` scores) |
| Example | Classifying documents with TF-IDF features (linear SVM), handwritten digits (RBF) |

```python
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.svm import SVC
svm = make_pipeline(StandardScaler(), SVC(kernel="rbf", C=10, gamma="scale")).fit(X_train, y_train)
```

## 11. k-nearest neighbors (k-NN)

**Type**: supervised, classification and regression; "lazy" (no training phase).
**Intuition**: tell me who your neighbors are: a new point gets the majority class (or the
average value) of the `k` training points closest to it.

```text
Distance (Euclidean): d(x, x') = sqrt(Σj (xj - x'j)^2)      (also Manhattan, cosine)
Classification: y_hat = most frequent class among the k nearest neighbors
Regression:     y_hat = mean (or distance-weighted mean) of their values
```

**Training**: store the data, optionally in a KD-tree or ball tree to speed up queries.
**Hyperparameters**: `n_neighbors` (default 5; small `k` = high variance, large `k` = high
bias; an odd `k` avoids ties in binary problems), `weights` (`uniform` or `distance`),
`metric`. **Assumptions**: nearby points share labels, the distance is meaningful (scaled
features, no irrelevant ones).

| | |
|---|---|
| Pros | Simple, no training, any boundary shape, naturally multiclass, adding data is instant |
| Cons | Prediction cost grows with `n`; **curse of dimensionality** (in many dimensions all points are almost equally far); sensitive to scale and irrelevant features |
| When not to use | Tens of dimensions or more on raw features, large `n` without an approximate index, latency-critical predictions |
| Metric | Accuracy, F1; RMSE for regression |
| Example | "Customers similar to you bought"; and, with embeddings, the vector search behind RAG (§22) |

```python
from sklearn.neighbors import KNeighborsClassifier
knn = make_pipeline(StandardScaler(), KNeighborsClassifier(n_neighbors=7, weights="distance"))
knn.fit(X_train, y_train)
```

## 12. Naive Bayes

**Type**: supervised, classification. **Intuition**: apply Bayes' theorem, and assume that,
**once the class is known**, each feature brings independent evidence. A spam filter
multiplies "how typical is the word *winner* in spam" by "how typical is *invoice* in spam",
and compares with the same product for normal mail.

```text
Bayes' theorem:  P(y | x) = P(x | y) * P(y) / P(x)
Naive assumption (conditional independence given the class):
                 P(x1, ..., xp | y) = Π_j P(xj | y)
Prediction:      y_hat = argmax_y [ log P(y) + Σ_j log P(xj | y) ]   (P(x) is the same for every class)
Laplace / additive smoothing for counts: P(word | y) = (count + α) / (total + α * vocabulary_size)
```

The assumption is **conditional** independence given the class, not independence of the
features overall. It is almost never true, yet the classifier often ranks classes well
because only the argmax matters. **Variants**: `GaussianNB` (continuous features, a normal
distribution per class), `MultinomialNB` (word counts, TF-IDF), `ComplementNB` (imbalanced
text), `BernoulliNB` (binary features), `CategoricalNB`. **Training**: one pass to count
frequencies or estimate means and variances. **Hyperparameters**: `alpha` (smoothing),
`var_smoothing` (Gaussian).

| | |
|---|---|
| Pros | Extremely fast to train and predict, works with little data and many features, a strong text baseline |
| Cons | Probabilities are badly calibrated (pushed toward 0 and 1); correlated features are double-counted |
| When not to use | When interactions between features determine the class; when you need trustworthy probabilities (calibrate, or use logistic regression) |
| Metric | Accuracy, F1 (macro for multiclass) |
| Example | Spam filtering, language or topic detection, sentiment baselines |

```python
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.naive_bayes import MultinomialNB
nb = make_pipeline(TfidfVectorizer(), MultinomialNB(alpha=0.1)).fit(texts_train, labels_train)
```

## 13. K-means

**Type**: unsupervised, clustering. **Intuition**: place `k` centers, assign each point to
its nearest center, move each center to the mean of its points, repeat until nothing changes.

```mermaid
flowchart LR
    I["Initialize k centers<br/>(k-means++)"] --> A["Assign each point<br/>to the nearest center"]
    A --> U["Move each center to the<br/>mean of its points"]
    U --> C{"Assignments<br/>changed?"}
    C -->|"yes"| A
    C -->|"no"| E(["Done: k clusters<br/>(local optimum)"])
```

```text
Objective (inertia, within-cluster sum of squares):
    minimize  Σ_i  min_j ‖xi - μj‖^2      over the centers μ1..μk
Lloyd's algorithm alternates: assignment step, then update step μj = mean of the points in cluster j
```

Each step can only lower the objective, so the algorithm converges, but to a **local**
minimum: scikit-learn runs several initializations (`n_init`) and keeps the best. **k-means++**
(Arthur and Vassilvitskii, 2007) spreads the initial centers apart. **Hyperparameters**:
`n_clusters` (choose with the silhouette score, the elbow of the inertia curve, or domain
knowledge), `n_init`, `init`. `MiniBatchKMeans` scales to millions of points.
**Assumptions**: clusters are roughly spherical (convex, isotropic), of similar size and
variance; features scaled.

| | |
|---|---|
| Pros | Simple, fast (linear in `n` per iteration), centers are interpretable prototypes |
| Cons | `k` must be given; local minima; outliers drag centers; every point is forced into a cluster |
| When not to use | Elongated, nested or ring-shaped clusters, very different cluster sizes or densities (use DBSCAN, Gaussian mixtures or hierarchical clustering) |
| Metric | Silhouette score, inertia (to compare `k`), ARI when labels exist |
| Example | Customer segmentation, color quantization of images, grouping document embeddings |

```python
from sklearn.cluster import KMeans
from sklearn.metrics import silhouette_score
for k in range(2, 9):
    labels = KMeans(n_clusters=k, n_init=10, random_state=0).fit_predict(X_scaled)
    print(k, silhouette_score(X_scaled, labels))
```

## 14. Hierarchical clustering

**Type**: unsupervised, clustering. **Intuition** (agglomerative, the usual form): start with
every point as its own cluster, repeatedly merge the two closest clusters, until one remains.
The merge history is a tree, the **dendrogram**; cutting it at a height gives a flat
clustering, and different heights give coarser or finer groups.

```text
Linkage = distance between clusters A and B:
  single:   min distance between a point of A and a point of B   (chains, finds odd shapes)
  complete: max distance                                          (compact clusters)
  average:  mean of all pairwise distances
  ward:     merge the pair that least increases the total within-cluster variance (Euclidean only)
```

A dendrogram reads bottom-up: leaves are points, each horizontal join is a merge, and its
height is the distance at which the merge happened. A long vertical gap before the next merge
suggests a natural number of clusters. **Training**: the standard algorithm needs the
`n × n` distance matrix: `O(n^2)` memory and `O(n^2)` to `O(n^3)` time depending on linkage
and implementation. Divisive (top-down) variants exist but are rarer. **Hyperparameters**:
`linkage`, `metric`, and either `n_clusters` or `distance_threshold`.

| | |
|---|---|
| Pros | No `k` needed upfront, the dendrogram explains the structure at every scale, any distance metric (except Ward) |
| Cons | Quadratic memory, merges cannot be undone, sensitive to the linkage choice and to noise (single linkage chains) |
| When not to use | More than a few tens of thousands of points; when you only need a flat partition of large data (K-means, DBSCAN) |
| Metric | Silhouette score, cophenetic correlation (how well the tree preserves distances) |
| Example | Phylogenetic trees, grouping products into a category hierarchy |

```python
from scipy.cluster.hierarchy import linkage, dendrogram, fcluster
Z = linkage(X_scaled, method="ward")
labels = fcluster(Z, t=4, criterion="maxclust")  # cut into 4 clusters
dendrogram(Z)                                    # draw with matplotlib
```

## 15. DBSCAN

**Type**: unsupervised, clustering with noise detection (Ester et al., 1996). **Intuition**:
clusters are dense regions separated by sparse regions. A point with enough neighbors close by
is the heart of a cluster; clusters grow by chaining such points; isolated points are noise.

```text
Neighborhood:  N_eps(p) = { q : dist(p, q) <= eps }
Core point:    |N_eps(p)| >= minPts          (scikit-learn counts p itself; parameter min_samples)
Border point:  not a core point, but inside the eps-neighborhood of a core point
Noise point:   neither (scikit-learn label -1)
Cluster:       a maximal set of points density-connected through core points
```

**Training**: for each unvisited point, find its neighbors; if it is a core point, start a
cluster and expand it through the neighbors of every core point reached. Border points
reachable from two clusters go to the first one found, so results can depend slightly on data
order. **Hyperparameters**: `eps` (neighborhood radius; scikit-learn default 0.5, almost
never right as is) and `min_samples` (default 5). Choose `eps` from the "knee" of a sorted
k-distance plot (each point's distance to its k-th nearest neighbor); a common rule of thumb
for `minPts` is at least the dimension + 1, often twice the dimension (Schubert et al., 2017).
**Assumptions**: clusters share a similar density; the distance is meaningful.

| | |
|---|---|
| Pros | Finds clusters of arbitrary shape, labels outliers, no `k` to choose, robust to noise |
| Cons | One global `eps` fails when densities vary; sensitive to `eps`; distances lose meaning in high dimension; border points ambiguous |
| When not to use | Clusters with very different densities (use **HDBSCAN**, in scikit-learn since 1.3), raw high-dimensional data (reduce first) |
| Metric | Share of noise points, silhouette on non-noise points (with care: silhouette favors convex clusters), DBCV |
| Example | Hot spots in GPS traces, fraud rings, detecting anomalous sensor readings |

```python
from sklearn.cluster import DBSCAN
labels = DBSCAN(eps=0.3, min_samples=10).fit_predict(X_scaled)
n_clusters = len(set(labels)) - (1 if -1 in labels else 0)
```

## 16. Principal component analysis (PCA)

**Type**: unsupervised, dimensionality reduction (Pearson, 1901; Hotelling, 1933).
**Intuition**: rotate the axes so the first new axis points along the direction where the data
spreads the most, the second along the next largest spread at a right angle to the first, and
so on; then keep only the first few axes.

```text
1. Center the data: X <- X - mean(X)        (standardize too if features have different units)
2. Covariance matrix: C = X^T X / (n - 1)     (p × p)
3. Eigen-decomposition: C vk = λk vk,  λ1 >= λ2 >= ... >= λp >= 0
   vk = k-th principal component (direction), λk = variance of the data along it
4. Projection onto the first d components: Z = X * [v1 ... vd]
Explained variance ratio of component k = λk / (λ1 + ... + λp)
In practice computed with the SVD X = U S V^T: components are the rows of V^T, λk = sk^2 / (n - 1)
```

The components are **directions** (linear combinations of all features), not a selection of
the original features. **Hyperparameters**: `n_components` (an integer, or a fraction such as
`0.95` to keep 95% of the variance), `whiten`, `svd_solver`. **Assumptions**: the useful
structure is linear and the directions of large variance carry the signal.

| | |
|---|---|
| Pros | Fast, deterministic, decorrelates features, denoises, measurable information loss, speeds up later models |
| Cons | Linear only; components are hard to name; sensitive to scaling and outliers; high variance is not always the useful signal |
| When not to use | Curved manifolds (use UMAP/t-SNE for plots, an autoencoder for compression); when a feature subset with original names is required (use feature selection) |
| Metric | Explained variance ratio, reconstruction error |
| Example | Compressing hundreds of correlated sensor channels, plotting embeddings in 2D, eigenfaces |

```python
from sklearn.decomposition import PCA
pca = PCA(n_components=0.95).fit(X_scaled)      # keep 95% of the variance
print(pca.n_components_, pca.explained_variance_ratio_.cumsum())
Z = pca.transform(X_scaled)
```

## 17. Neural network (multilayer perceptron, MLP)

**Type**: supervised (also used inside unsupervised models). **Intuition**: stack layers of
"weighted sum, then non-linear function"; each layer re-represents the data so the final layer
can separate it with a simple linear rule. The building blocks, backpropagation and gradient
descent are explained in [ai-fundamentals.md §4](ai-fundamentals.md#4-how-a-neural-network-learns).

```text
h1    = ReLU(W1 * x + b1)
h2    = ReLU(W2 * h1 + b2)
y_hat = softmax(W3 * h2 + b3)       (classification; identity output for regression)
Loss: cross-entropy (classification) or MSE (regression), minimized by SGD/Adam via backpropagation
```

With one hidden layer wide enough and a non-linear activation, an MLP can approximate any
continuous function on a bounded region (universal approximation theorem, Cybenko 1989,
Hornik 1991); this says nothing about how much data or training it needs.
**Hyperparameters**: number and width of layers, activation, learning rate, batch size,
epochs and early stopping, L2 (`alpha` in scikit-learn), dropout (PyTorch).
**Assumptions**: enough data for the number of parameters; scaled inputs.

| | |
|---|---|
| Pros | Learns non-linear interactions automatically, flexible output (multi-label, multi-output), the basis of all deep learning |
| Cons | Needs more data and tuning than trees, non-convex (results vary with the seed), black box; scikit-learn's `MLPClassifier` runs on CPU only |
| When not to use | Small or medium tabular data (gradient boosting usually wins); when you need an explanation |
| Metric | Same as the task (accuracy, F1, ROC-AUC, RMSE); watch validation loss for overfitting |
| Example | A classifier on top of sentence embeddings, small regression surrogates for simulations |

```python
from sklearn.neural_network import MLPClassifier
mlp = make_pipeline(StandardScaler(),
                    MLPClassifier(hidden_layer_sizes=(64, 32), alpha=1e-4,
                                  early_stopping=True, max_iter=500, random_state=0))
mlp.fit(X_train, y_train)
```

## 18. Convolutional neural network (CNN)

**Type**: supervised deep learning (also self-supervised pretraining). **Intuition**: instead
of connecting every pixel to every neuron, slide small learned filters (for example 3 × 3)
over the image; the same filter detects the same pattern (an edge, then a texture, then an
eye) anywhere. Pooling shrinks the map so deeper layers see larger regions. LeCun et al.
(1998, LeNet-5) established the design; AlexNet (2012) made it dominant on ImageNet.

```text
Convolution (as implemented in deep learning frameworks, technically a cross-correlation):
    out(i, j) = Σm Σn Σc in(c, i + m, j + n) * K(c, m, n) + b
Output size per dimension: floor((W - F + 2P) / S) + 1     (W input, F filter, P padding, S stride)
Typical stack: [conv -> ReLU -> (batch norm) -> pool] × N -> flatten or global pool -> dense -> softmax
```

**Training**: backpropagation on labeled images, usually starting from a pretrained network
(**transfer learning**: replace the last layer, fine-tune). **Hyperparameters**: architecture
(ResNet, EfficientNet, ConvNeXt), filter count and size, learning rate, data augmentation
(flips, crops, color jitter). **Assumptions**: local patterns matter and are
translation-invariant; grid-shaped input (images, spectrograms, also 1D signals).

| | |
|---|---|
| Pros | Parameter-efficient (shared weights), strong inductive bias for images, mature pretrained models |
| Cons | Needs many labeled images or a pretrained start, GPU for training, limited global context (vision Transformers compete or win at scale) |
| When not to use | Tabular data; problems where position in the grid carries no local structure |
| Metric | Top-1/top-5 accuracy, F1; mAP for detection, IoU for segmentation |
| Example | Visual inspection of manufactured parts, medical image triage, keyword spotting on audio spectrograms |

```python
import torch.nn as nn
cnn = nn.Sequential(                                   # input: 1 × 28 × 28 grayscale images
    nn.Conv2d(1, 16, kernel_size=3, padding=1), nn.ReLU(), nn.MaxPool2d(2),   # 16 × 14 × 14
    nn.Conv2d(16, 32, kernel_size=3, padding=1), nn.ReLU(), nn.MaxPool2d(2),  # 32 × 7 × 7
    nn.Flatten(), nn.Linear(32 * 7 * 7, 10))           # 10 class logits (use CrossEntropyLoss)
```

## 19. Recurrent neural networks (RNN, LSTM, GRU)

**Type**: supervised deep learning on sequences. **Intuition**: read the sequence one step at
a time and carry a hidden state, a running summary of what has been seen so far; the same
weights are applied at every step.

```text
Simple RNN:  h_t = tanh(Wx * x_t + Wh * h_(t-1) + b)
LSTM (σ = sigmoid, ⊙ = element-wise product, [a, b] = concatenation):
    f_t = σ(Wf [h_(t-1), x_t] + bf)       forget gate
    i_t = σ(Wi [h_(t-1), x_t] + bi)       input gate
    o_t = σ(Wo [h_(t-1), x_t] + bo)       output gate
    c~_t = tanh(Wc [h_(t-1), x_t] + bc)   candidate memory
    c_t = f_t ⊙ c_(t-1) + i_t ⊙ c~_t      cell state: mostly additive updates
    h_t = o_t ⊙ tanh(c_t)
GRU: two gates (update, reset), no separate cell state, fewer parameters
```

**Training**: backpropagation through time (unroll the sequence, backpropagate through every
step). In a simple RNN the gradient is multiplied by the recurrent weights at every step, so it
**vanishes** or **explodes** over long sequences. The LSTM (Hochreiter and Schmidhuber, 1997)
introduced the gated, additive cell state to keep gradients flowing; the forget gate was added
later (Gers et al., 2000). The GRU (Cho et al., 2014) is a lighter variant. Gradient clipping
handles explosion. **Hyperparameters**: hidden size, number of layers, bidirectional or not,
dropout, sequence length, learning rate. **Assumptions**: order matters; a fixed-size state can
summarize the relevant past.

| | |
|---|---|
| Pros | Constant memory per step at inference, natural for streaming and variable-length input, small models work on-device |
| Cons | Training is sequential (hard to parallelize over time); long-range memory is improved, not solved, by gates |
| When not to use | Long text and most NLP (Transformers replaced them, see §20); tabular data |
| Metric | RMSE/MAE for forecasting, accuracy/F1 for sequence classification, perplexity for language modeling |
| Example | Forecasting energy load from past readings, gesture recognition from accelerometers |

```python
import torch.nn as nn
class Forecaster(nn.Module):
    def __init__(self, n_features, hidden=64):
        super().__init__()
        self.lstm = nn.LSTM(n_features, hidden, num_layers=2, batch_first=True, dropout=0.1)
        self.head = nn.Linear(hidden, 1)
    def forward(self, x):                 # x: batch × time × n_features
        out, _ = self.lstm(x)
        return self.head(out[:, -1])      # predict the next value from the last hidden state
```

State-space models (Mamba) revive the recurrent idea with parallel training; they appear in
current hybrid LLMs ([model-taxonomy.md §3](model-taxonomy.md#3-axis-2-by-how-the-model-is-built-architecture)).

## 20. Transformer (BERT, GPT)

**Type**: deep learning, usually **self-supervised** pretraining then supervised or
reinforcement fine-tuning (Vaswani et al., 2017). **Intuition**: instead of reading tokens one
after another like an RNN, every token looks at every other token at once and takes a weighted
average of what it finds relevant (**attention**).

```text
Attention(Q, K, V) = softmax(Q * K^T / sqrt(d_k)) * V
Q, K, V = queries, keys and values, linear projections of the token vectors; d_k = key size
```

| | BERT (Devlin et al., 2018) | GPT (Radford et al., 2018 onward) |
|---|---|---|
| Part of the Transformer | Encoder only, bidirectional attention | Decoder only, causal attention (left context only) |
| Pretraining objective | Masked language modeling | Next-token prediction |
| Typical use | Classification, entity extraction, embeddings, reranking | Generation: chat, code, reasoning, every LLM this project serves |

The internals (tokenizer, embeddings, positional encoding, attention variants, feed-forward
blocks, KV cache, sampling) are covered in depth in [llm-anatomy.md](llm-anatomy.md), in
particular [§5](llm-anatomy.md#5-the-transformer-block) and
[§6](llm-anatomy.md#6-encoder-only-decoder-only-encoder-decoder).

| | |
|---|---|
| Pros | Parallel training over the whole sequence, long-range dependencies, scales predictably with data and compute, one architecture for text, images, audio, code |
| Cons | Attention cost grows with the square of the sequence length; pretraining needs huge data and compute; inference memory (KV cache) |
| When not to use | Small tabular datasets; when a 1-MB model must run on a microcontroller |
| Metric | Perplexity (pretraining), task metrics (accuracy, F1, exact match), benchmark suites ([ai-landscape.md §4](ai-landscape.md#4-evaluation-and-benchmarks)) |
| Example | BERT-family sentiment classifier; GPT-style chat assistant; the embedding models in this project's catalog |

## 21. Autoencoder

**Type**: unsupervised / self-supervised (the input is its own target). **Intuition**: force
the data through a narrow **bottleneck** and ask the network to rebuild it; to succeed, the
encoder must keep only the essential structure. Hinton and Salakhutdinov (2006) showed deep
autoencoders beat PCA for compressing images and documents.

```text
z  = encoder(x)        (low-dimensional code, the "latent")
x' = decoder(z)
minimize ‖x - x'‖^2    (or cross-entropy for binary inputs)
Anomaly score = reconstruction error of a new x
```

A linear autoencoder with squared error learns the same subspace as PCA; the non-linear
activations are what make it more powerful. **Variants**: denoising (corrupt the input,
reconstruct the clean version), sparse (penalize active units; **sparse autoencoders** are
now used to find interpretable features inside LLMs), variational (VAE, Kingma and Welling,
2013: a probabilistic latent you can sample from, a generative model; the VAE inside latent
diffusion image generators compresses images to a latent space). **Hyperparameters**:
bottleneck size, depth, noise level, regularization weight. **Assumptions**: normal data lies
near a lower-dimensional structure that the bottleneck can capture.

| | |
|---|---|
| Pros | Non-linear compression and denoising, needs no labels, a natural anomaly detector trained on normal data only |
| Cons | Can learn a near-identity map if the bottleneck is too wide; reconstruction quality is not the same as useful features; tuning |
| When not to use | When PCA already explains most of the variance; when you have labels for the real task (train a supervised model) |
| Metric | Reconstruction error; for anomaly detection precision/recall at a threshold, PR-AUC |
| Example | Detecting abnormal vibration patterns on a production line, denoising scanned documents |

```python
import torch.nn as nn
autoencoder = nn.Sequential(
    nn.Linear(784, 128), nn.ReLU(), nn.Linear(128, 16),     # encoder: 784 -> 16
    nn.ReLU(), nn.Linear(16, 128), nn.ReLU(), nn.Linear(128, 784))  # decoder: 16 -> 784
loss_fn = nn.MSELoss()                                       # loss_fn(autoencoder(x), x)
```

## 22. How classical machine learning relates to LLMs

LLMs did not replace these algorithms; they are often combined with them.

| Classical idea | Where it appears around LLMs |
|---|---|
| **k-NN on embeddings** | Vector search in **RAG** is nearest-neighbor search (usually cosine similarity) over embedding vectors, made fast by approximate indexes such as HNSW ([llm-anatomy.md §12](llm-anatomy.md#12-embeddings-rag-and-reranking)) |
| **K-means, DBSCAN/HDBSCAN on embeddings** | Topic discovery and deduplication of documents or chat logs; IVF vector indexes partition vectors with K-means |
| **PCA, UMAP, t-SNE** | Projecting embeddings to 2D to inspect clusters; PCA also to shrink embedding dimension before indexing |
| **Logistic regression** | The **classifier head** on top of a BERT-style encoder is a linear layer plus softmax, that is multinomial logistic regression on the embedding. **Linear probes** (Alain and Bengio, 2016) train a logistic regression on a model's hidden states to test what information they contain. The LLM's own output head (linear layer + softmax over the vocabulary, [llm-anatomy.md §7](llm-anatomy.md#7-output-head-logits-and-sampling)) has the same mathematical form |
| **Embeddings + a small classifier** | A cheap, fast alternative to prompting an LLM for every item: embed texts once, train logistic regression, an SVM or gradient boosting on the vectors |
| **Gradient boosting** | Still the usual first choice for tabular prediction (prices, risk, churn); an LLM is not a better tabular regressor by default |
| **Autoencoders** | Sparse autoencoders for interpretability; the VAE in image generators |
| **Transformer** | An LLM **is** a Transformer trained self-supervised on next-token prediction, then fine-tuned ([training-and-fine-tuning.md §2](training-and-fine-tuning.md#2-the-life-cycle-of-a-model)) |
| **Regularization, validation, early stopping** | The same discipline applies to LoRA fine-tuning ([training-and-fine-tuning.md §8](training-and-fine-tuning.md#8-hyperparameters-and-evaluation)) |
| **Precision, recall, F1** | Evaluating an LLM used as a classifier or extractor, and evaluating retrieval in RAG (recall@k) |

## 23. Running these algorithms with this project

local-ai-infra is an **inference server for LLMs and related deep models** (chat, completion,
embedding, reranking, speech, through llama.cpp, vLLM and Ollama behind the API front). It does
**not** train or serve scikit-learn models, and scikit-learn is not one of its dependencies
(checked in `pyproject.toml` and `src/` on 2026-12-16). Classical algorithms run on any CPU,
in a separate Python environment:

```bash
python3 -m venv ~/ml-env
~/ml-env/bin/pip install scikit-learn pandas matplotlib    # add torch for §18, §19, §21
~/ml-env/bin/python my_experiment.py
```

Where the project helps is as a **source of embeddings**. The API front proxies
`POST /v1/embeddings` to a runtime serving an embedding model (llama.cpp with an embedding
model or `--embeddings`, vLLM with a pooling model, Ollama;
[api-front.md](../administration/api-front.md#endpoints-and-runtime-support)), and the catalog
has an `embedding` category (for example BGE-M3, Qwen3-Embedding-0.6B in
`config/catalog/seed.yaml`). The vectors can then feed any algorithm in this chapter:

```python
import httpx, numpy as np
from sklearn.cluster import KMeans

texts = ["reset my password", "VPN drops every hour", "forgot login", "slow Wi-Fi"]
resp = httpx.post("https://ai.example.org:8443/v1/embeddings",
                  headers={"Authorization": f"Bearer {open('/path/to/token').read().strip()}"},
                  json={"model": "qwen3-embedding-0.6b", "input": texts},
                  verify="/path/to/ca.crt")
X = np.array([item["embedding"] for item in resp.json()["data"]])
print(KMeans(n_clusters=2, n_init=10, random_state=0).fit_predict(X))
```

Use the model name your deployment exposes (`local-ai api models` lists the routing table),
and a token with the `inference` scope. Keep the same embedding model for every vector you
compare. No data leaves the host, which matters when the texts are confidential
([ai-landscape.md §2](ai-landscape.md#2-privacy-and-why-local-inference)).

## 24. Corrections and qualifications to the common cheat sheet

Points where one-line summaries usually go wrong, checked against the sources below:

| # | Common claim | What the sources say |
|---|---|---|
| 1 | "Logistic regression is a regression algorithm" | It models a probability but is used as a **classifier**; its loss is log loss, not squared error |
| 2 | "Naive Bayes assumes the features are independent" | It assumes **conditional** independence **given the class**. Its class ranking is often good even when the assumption fails; its probabilities are not reliable |
| 3 | "Random forest takes a majority vote" | Breiman's paper votes; scikit-learn **averages class probabilities**. Each split also samples features, not only each tree's rows |
| 4 | "Adding trees to a random forest causes overfitting" | It does not: the error converges as trees are added. Gradient boosting, by contrast, **does** overfit with too many rounds unless the learning rate and early stopping control it |
| 5 | "The SVM kernel maps data into a higher-dimensional space" | Only **implicitly**: the kernel computes dot products in that space without constructing it (the RBF feature space is infinite-dimensional) |
| 6 | "SVMs output probabilities" | Not natively. Probabilities come from a calibration fitted afterwards (Platt scaling, now `CalibratedClassifierCV` in scikit-learn; the old `probability=True` is deprecated since 1.9) and can disagree with `predict` |
| 7 | "PCA selects the most important features" | It builds new **directions** (combinations of all features) ordered by variance; high variance is not necessarily relevance to a target |
| 8 | "DBSCAN needs no parameters" | It needs no `k`, but `eps` and `minPts` (`min_samples`) control everything, and one `eps` cannot fit clusters of different densities |
| 9 | "K-means finds the best clustering" | It finds a **local** minimum of the inertia for a given `k`, assuming roughly spherical, similar-size clusters |
| 10 | "LSTMs solve the vanishing gradient problem" | They **mitigate** it with an additive cell state and gates; very long dependencies remain hard. The forget gate is from Gers et al. (2000), not the 1997 paper |
| 11 | "Decision trees need feature scaling" | They do not (splits depend on order only); k-NN, SVM, K-means, PCA and regularized linear models do |
| 12 | "Deep learning beats everything" | Not on medium-size tabular data, where tree ensembles still lead in a 2022 benchmark of 45 datasets (Grinsztajn et al.) |

## Sources

All checked 2026-12-16 unless noted.

- scikit-learn user guide (stable, 1.10; the snippets in this chapter were run with scikit-learn 1.10.0 and SciPy on 2026-12-16, PyTorch snippets were not run): supervised learning https://scikit-learn.org/stable/supervised_learning.html ; unsupervised learning https://scikit-learn.org/stable/unsupervised_learning.html ; linear models https://scikit-learn.org/stable/modules/linear_model.html ; trees https://scikit-learn.org/stable/modules/tree.html ; ensembles (random forests, histogram gradient boosting) https://scikit-learn.org/stable/modules/ensemble.html ; SVM https://scikit-learn.org/stable/modules/svm.html ; nearest neighbors https://scikit-learn.org/stable/modules/neighbors.html ; Naive Bayes https://scikit-learn.org/stable/modules/naive_bayes.html ; clustering (K-means, hierarchical, DBSCAN, HDBSCAN, silhouette) https://scikit-learn.org/stable/modules/clustering.html ; PCA https://scikit-learn.org/stable/modules/decomposition.html#pca ; neural networks https://scikit-learn.org/stable/modules/neural_networks_supervised.html ; cross-validation https://scikit-learn.org/stable/modules/cross_validation.html ; metrics https://scikit-learn.org/stable/modules/model_evaluation.html ; preprocessing https://scikit-learn.org/stable/modules/preprocessing.html ; choosing an estimator https://scikit-learn.org/stable/machine_learning_map.html
- SciPy hierarchical clustering (`linkage`, `dendrogram`, `fcluster`). https://docs.scipy.org/doc/scipy/reference/cluster.hierarchy.html
- Hastie, Tibshirani and Friedman, "The Elements of Statistical Learning", 2nd ed., 2009 (bias-variance, regularization, trees, boosting). https://hastie.su.domains/ElemStatLearn/
- Breiman, "Random Forests", Machine Learning 45, 2001. https://doi.org/10.1023/A:1010933404324
- Breiman, Friedman, Olshen and Stone, "Classification and Regression Trees" (CART), 1984. https://doi.org/10.1201/9781315139470
- Friedman, "Greedy Function Approximation: A Gradient Boosting Machine", Annals of Statistics 29(5), 2001. https://doi.org/10.1214/aos/1013203451
- Chen and Guestrin, "XGBoost: A Scalable Tree Boosting System", KDD 2016. https://arxiv.org/abs/1603.02754
- Ke et al., "LightGBM: A Highly Efficient Gradient Boosting Decision Tree", NeurIPS 2017. https://papers.nips.cc/paper/6907-lightgbm-a-highly-efficient-gradient-boosting-decision-tree
- Prokhorenkova et al., "CatBoost: unbiased boosting with categorical features", NeurIPS 2018. https://arxiv.org/abs/1706.09516
- Grinsztajn, Oyallon and Varoquaux, "Why do tree-based models still outperform deep learning on tabular data?", NeurIPS 2022 Datasets and Benchmarks. https://arxiv.org/abs/2207.08815
- Cortes and Vapnik, "Support-Vector Networks", Machine Learning 20, 1995. https://doi.org/10.1007/BF00994018
- Boser, Guyon and Vapnik, "A Training Algorithm for Optimal Margin Classifiers", COLT 1992. https://doi.org/10.1145/130385.130401
- Platt, "Probabilistic Outputs for Support Vector Machines", 1999 (Platt scaling; **not re-read, cited through the scikit-learn SVM page**).
- Arthur and Vassilvitskii, "k-means++: The Advantages of Careful Seeding", SODA 2007. https://dl.acm.org/doi/10.5555/1283383.1283494
- Ester, Kriegel, Sander and Xu, "A Density-Based Algorithm for Discovering Clusters in Large Spatial Databases with Noise", KDD 1996. https://cdn.aaai.org/KDD/1996/KDD96-037.pdf
- Schubert, Sander, Ester, Kriegel and Xu, "DBSCAN Revisited, Revisited: Why and How You Should (Still) Use DBSCAN", ACM TODS 42(3), 2017 (parameter heuristics). https://doi.org/10.1145/3068335
- Campello, Moulavi and Sander, "Density-Based Clustering Based on Hierarchical Density Estimates" (HDBSCAN), PAKDD 2013. https://doi.org/10.1007/978-3-642-37456-2_14
- Pearson, "On Lines and Planes of Closest Fit to Systems of Points in Space", 1901. https://doi.org/10.1080/14786440109462720 ; Hotelling, "Analysis of a complex of statistical variables into principal components", 1933. https://doi.org/10.1037/h0071325
- Rousseeuw, "Silhouettes: a graphical aid to the interpretation and validation of cluster analysis", 1987. https://doi.org/10.1016/0377-0427(87)90125-7
- Cybenko, "Approximation by superpositions of a sigmoidal function", 1989. https://doi.org/10.1007/BF02551274 ; Hornik, "Approximation capabilities of multilayer feedforward networks", 1991. https://doi.org/10.1016/0893-6080(91)90009-T
- LeCun, Bottou, Bengio and Haffner, "Gradient-Based Learning Applied to Document Recognition", Proc. IEEE 86(11), 1998. https://doi.org/10.1109/5.726791
- Krizhevsky, Sutskever and Hinton, "ImageNet Classification with Deep Convolutional Neural Networks" (AlexNet), NeurIPS 2012. https://papers.nips.cc/paper/4824-imagenet-classification-with-deep-convolutional-neural-networks
- Hochreiter and Schmidhuber, "Long Short-Term Memory", Neural Computation 9(8), 1997. https://doi.org/10.1162/neco.1997.9.8.1735
- Gers, Schmidhuber and Cummins, "Learning to Forget: Continual Prediction with LSTM", Neural Computation 12(10), 2000. https://doi.org/10.1162/089976600300015015
- Cho et al., "Learning Phrase Representations using RNN Encoder-Decoder for Statistical Machine Translation" (GRU), 2014. https://arxiv.org/abs/1406.1078
- Vaswani et al., "Attention Is All You Need", 2017. https://arxiv.org/abs/1706.03762
- Devlin et al., "BERT", 2018. https://arxiv.org/abs/1810.04805 ; Radford et al., "Improving Language Understanding by Generative Pre-Training" (GPT), OpenAI, 2018. https://cdn.openai.com/research-covers/language-unsupervised/language_understanding_paper.pdf
- Hinton and Salakhutdinov, "Reducing the Dimensionality of Data with Neural Networks", Science 313, 2006. https://doi.org/10.1126/science.1127647
- Kingma and Welling, "Auto-Encoding Variational Bayes", 2013. https://arxiv.org/abs/1312.6114
- Bricken et al. (Anthropic), "Towards Monosemanticity: Decomposing Language Models With Dictionary Learning", 2023 (sparse autoencoders on LLM activations). https://transformer-circuits.pub/2023/monosemantic-features
- Alain and Bengio, "Understanding intermediate layers using linear classifier probes", 2016. https://arxiv.org/abs/1610.01644
- McInnes, Healy and Melville, "UMAP", 2018. https://arxiv.org/abs/1802.03426 ; van der Maaten and Hinton, "Visualizing Data using t-SNE", JMLR 2008. https://www.jmlr.org/papers/v9/vandermaaten08a.html
- Malkov and Yashunin, "Efficient and robust approximate nearest neighbor search using HNSW graphs", 2016. https://arxiv.org/abs/1603.09320
- Project: [api-front.md](../administration/api-front.md) (embeddings endpoint per runtime), `config/catalog/seed.yaml` (embedding models), `src/local_ai_infra/apifront/capabilities.py`.
