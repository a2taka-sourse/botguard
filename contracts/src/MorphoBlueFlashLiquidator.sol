// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

/// @title MorphoBlueFlashLiquidator (BotGuard Track A)
/// @notice Zero-custody, 0%-flashloan Morpho Blue liquidator using Morpho's native `onMorphoLiquidate` callback.
///         - No external flashloan provider needed (Morpho sends seized collateral before pulling repaid loanToken).
///         - Strict 3-tier key separation: cold `owner`, gas-only `executor`, immutable `PROFIT_VAULT`.
///         - Reverts atomically if post-swap net profit < `minProfit`.

interface IERC20 {
    function balanceOf(address account) external view returns (uint256);
    function approve(address spender, uint256 value) external returns (bool);
    function transfer(address to, uint256 value) external returns (bool);
}

interface IMorpho {
    struct MarketParams {
        address loanToken;
        address collateralToken;
        address oracle;
        address irm;
        uint256 lltv;
    }

    function liquidate(
        MarketParams memory marketParams,
        address borrower,
        uint256 seizedAssets,
        uint256 repaidShares,
        bytes memory data
    ) external returns (uint256, uint256);
}

interface ISwapRouter {
    struct ExactInputSingleParams {
        address tokenIn;
        address tokenOut;
        uint24 fee;
        address recipient;
        uint256 deadline;
        uint256 amountIn;
        uint256 amountOutMinimum;
        uint160 sqrtPriceLimitX96;
    }

    struct ExactInputParams {
        bytes path;
        address recipient;
        uint256 deadline;
        uint256 amountIn;
        uint256 amountOutMinimum;
    }

    function exactInputSingle(ExactInputSingleParams calldata params) external payable returns (uint256 amountOut);
    function exactInput(ExactInputParams calldata params) external payable returns (uint256 amountOut);
}

contract MorphoBlueFlashLiquidator {
    address public immutable MORPHO;
    address public immutable UNISWAP_V3_ROUTER;
    address public immutable PROFIT_VAULT;

    address public owner;
    address public executor;
    bool public paused;
    uint256 private _inCallback;

    mapping(address => bool) public allowedTokens;

    struct CallbackData {
        address loanToken;
        address collateralToken;
        uint256 minProfit;
        uint256 deadline;
        uint24 directFee;
        bytes swapPath;
        bytes32 intentHash;
        address borrower;
    }

    event MorphoLiquidationExecuted(
        address indexed borrower,
        address indexed collateralToken,
        address indexed loanToken,
        uint256 repaidAssets,
        uint256 netProfit,
        bytes32 intentHash
    );
    event ExecutorUpdated(address indexed oldExecutor, address indexed newExecutor);
    event PausedUpdated(bool paused);

    error OnlyOwner();
    error OnlyExecutor();
    error OnlyMorpho();
    error ContractPaused();
    error ReentrancyGuard();
    error ExpiredDeadline();
    error TokenNotAllowed();
    error InsufficientProfit(uint256 actual, uint256 required);
    error SafeTransferFailed();
    error SafeApproveFailed();

    modifier onlyOwner() {
        if (msg.sender != owner) revert OnlyOwner();
        _;
    }

    modifier onlyExecutor() {
        if (msg.sender != executor) revert OnlyExecutor();
        _;
    }

    constructor(
        address _morpho,
        address _uniswapV3Router,
        address _profitVault,
        address _executor,
        address[] memory _initialTokens
    ) {
        require(
            _morpho != address(0) &&
            _uniswapV3Router != address(0) &&
            _profitVault != address(0) &&
            _executor != address(0),
            "zero addr"
        );
        MORPHO = _morpho;
        UNISWAP_V3_ROUTER = _uniswapV3Router;
        PROFIT_VAULT = _profitVault;
        owner = msg.sender;
        executor = _executor;

        for (uint256 i = 0; i < _initialTokens.length; i++) {
            allowedTokens[_initialTokens[i]] = true;
        }
    }

    function executeLiquidation(
        IMorpho.MarketParams calldata marketParams,
        address borrower,
        uint256 seizedAssets,
        uint256 repaidShares,
        uint256 minProfit,
        uint256 deadline,
        uint24 directFee,
        bytes calldata swapPath,
        bytes32 intentHash
    ) external onlyExecutor {
        if (paused) revert ContractPaused();
        if (_inCallback != 0) revert ReentrancyGuard();
        if (block.timestamp > deadline) revert ExpiredDeadline();
        if (!allowedTokens[marketParams.loanToken] || !allowedTokens[marketParams.collateralToken]) {
            revert TokenNotAllowed();
        }

        CallbackData memory cb = CallbackData({
            loanToken: marketParams.loanToken,
            collateralToken: marketParams.collateralToken,
            minProfit: minProfit,
            deadline: deadline,
            directFee: directFee,
            swapPath: swapPath,
            intentHash: intentHash,
            borrower: borrower
        });

        _inCallback = 1;
        IMorpho(MORPHO).liquidate(marketParams, borrower, seizedAssets, repaidShares, abi.encode(cb));
        _inCallback = 0;

        // Sweep 100% net profit in loanToken directly to immutable PROFIT_VAULT
        uint256 profit = IERC20(marketParams.loanToken).balanceOf(address(this));
        if (profit > 0) {
            _safeTransfer(marketParams.loanToken, PROFIT_VAULT, profit);
        }
    }

    /// @notice Morpho Blue native callback: seized collateral is already in this contract!
    function onMorphoLiquidate(uint256 repaidAssets, bytes calldata data) external {
        if (msg.sender != MORPHO) revert OnlyMorpho();
        if (_inCallback != 1) revert ReentrancyGuard();
        _inCallback = 2;

        CallbackData memory cb = abi.decode(data, (CallbackData));
        if (cb.collateralToken != cb.loanToken) {
            uint256 colBal = IERC20(cb.collateralToken).balanceOf(address(this));
            _safeApprove(cb.collateralToken, UNISWAP_V3_ROUTER, colBal);
            if (cb.swapPath.length == 0) {
                ISwapRouter(UNISWAP_V3_ROUTER).exactInputSingle(
                    ISwapRouter.ExactInputSingleParams({
                        tokenIn: cb.collateralToken,
                        tokenOut: cb.loanToken,
                        fee: cb.directFee,
                        recipient: address(this),
                        deadline: cb.deadline,
                        amountIn: colBal,
                        amountOutMinimum: repaidAssets + cb.minProfit,
                        sqrtPriceLimitX96: 0
                    })
                );
            } else {
                ISwapRouter(UNISWAP_V3_ROUTER).exactInput(
                    ISwapRouter.ExactInputParams({
                        path: cb.swapPath,
                        recipient: address(this),
                        deadline: cb.deadline,
                        amountIn: colBal,
                        amountOutMinimum: repaidAssets + cb.minProfit
                    })
                );
            }
            _safeApprove(cb.collateralToken, UNISWAP_V3_ROUTER, 0);
        }

        uint256 bal = IERC20(cb.loanToken).balanceOf(address(this));
        if (bal < repaidAssets + cb.minProfit) {
            uint256 actual = bal > repaidAssets ? bal - repaidAssets : 0;
            revert InsufficientProfit(actual, cb.minProfit);
        }

        // Approve Morpho to pull `repaidAssets`; remaining `bal - repaidAssets` is swept to PROFIT_VAULT
        _safeApprove(cb.loanToken, MORPHO, repaidAssets);

        emit MorphoLiquidationExecuted(
            cb.borrower,
            cb.collateralToken,
            cb.loanToken,
            repaidAssets,
            bal - repaidAssets,
            cb.intentHash
        );
    }

    function setExecutor(address newExecutor) external onlyOwner {
        require(newExecutor != address(0), "zero addr");
        emit ExecutorUpdated(executor, newExecutor);
        executor = newExecutor;
    }

    function setPaused(bool _paused) external onlyOwner {
        paused = _paused;
        emit PausedUpdated(_paused);
    }

    function setTokenAllowed(address token, bool allowed) external onlyOwner {
        allowedTokens[token] = allowed;
    }

    function _safeTransfer(address token, address to, uint256 value) internal {
        (bool ok, bytes memory data) = token.call(abi.encodeWithSelector(IERC20.transfer.selector, to, value));
        if (!ok || (data.length > 0 && !abi.decode(data, (bool)))) revert SafeTransferFailed();
    }

    function _safeApprove(address token, address spender, uint256 value) internal {
        (bool ok, bytes memory data) = token.call(abi.encodeWithSelector(IERC20.approve.selector, spender, value));
        if (!ok || (data.length > 0 && !abi.decode(data, (bool)))) revert SafeApproveFailed();
    }
}
